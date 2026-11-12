"""Executors of ``extract.column_extractor`` and ``extract.slab_extractor``.

Design: docs/column-slab-extractors-design.md §3 (Ground facts), §6.2 / §6.3 (tool
interface) and §7 (storage); assist overlay per docs/llm-assisted-tools-architecture.md
§6.4.

Every call reads the whole project through the deterministic readers in
``cdm_ir.disciplines.structure.extractors.readers``, writes every fact of its tool in
one batched append (unchanged facts keep their refs; a fact the current reading no
longer yields gets a retraction revision) and returns one filtered page of slim cards.
The facts are built once per sheet state and memoised, so a repeat call only compares
them with Ground and pages the cards. The adapter stays thin: every decision about
marks, outlines, levels, panels or slabs is the readers'.

A member fact (instance, schedule row, field, panel) gets a new revision only when its
own value changes; the sheet content hash and reader version are recorded on each
sheet's coverage fact. A sheet that cannot be read (damaged, or listed in the compiler's
document catalogue but not on disk) is never taken as deleted: nothing is written for a
fact that may depend on it (``_write`` lists what counts). Such a fact keeps its current
Ground revision, is never retracted and is returned from Ground marked ``not_refreshed``;
one Ground does not have yet is not written and not listed, only counted (``not_written``).

The executors never call a model. An optional read-only assist overlay contributes
stored, verified proposals; they decorate the returned cards only
(``provenance: "llm_assisted"`` with ``assist_ref``) and never reach Ground. While a
background job of a task the call reads runs, ``data.assist`` says ``running`` with that
job's block; the call neither waits for it nor points at it.
"""

from __future__ import annotations

import math
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Collection, Hashable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, runtime_checkable

from cdm_ir.disciplines.structure.extractors.readers import (
    READER_VERSION,
    SheetNotFound,
    level_name_key,
    load_sheet,
    mark_key,
    project_unit_factor,
    split_subviews,
)
from cdm_ir.disciplines.structure.extractors.readers.column_bind import cross_bind, group_column_runs
from cdm_ir.disciplines.structure.extractors.readers.column_plan import level_range_dict, read_column_plan
from cdm_ir.disciplines.structure.extractors.readers.column_schedule import (
    inline_rows,
    read_column_schedule,
    schedule_counts,
)
from cdm_ir.disciplines.structure.extractors.readers.cross_sheet_rules import resolve_gaps
from cdm_ir.disciplines.structure.extractors.readers.entities import grade_fields, grade_letters, layer_role_source
from cdm_ir.disciplines.structure.extractors.readers.evidence_index import build_project_evidence
from cdm_ir.disciplines.structure.extractors.readers.gaps import (
    GAP_VALUE_CONFLICT,
    STATUS_CANDIDATES,
    STATUS_CONFLICT,
    STATUS_NOT_IN_SET,
    STATUS_NOT_STATED,
    STATUS_RESOLVED,
    STATUS_UNRESOLVED,
    column_gaps,
    cross_sheet_value_dict,
    slab_gaps,
)
from cdm_ir.disciplines.structure.extractors.readers.slab_rebar import read_slab_sheet
from cdm_ir.harness.admission import EMITTED_REF_LIMIT
from cdm_ir.kernel.contracts import RecordScope, canonical_hash, stable_id
from cdm_ir.review.evidence_boxes import CROSS_SHEET_VALUE_KIND, drawing_catalog

from .drawing_scope import (
    DRAWING_IDS_FIELD,
    DRAWING_IDS_MAX,
    DrawingScopeError,
    catalog_with,
    drawing_ids_property,
    elsewhere_warning,
    in_parallel,
    merged_warnings,
    resolve_drawing_scope,
    scope_error,
)
from .envelope import (
    EXTRACT_DATA_PROPERTIES,
    clip_summary,
    envelope_output_schema,
    host_rendered_bytes,
    wrap_empty,
    wrap_error,
    wrap_ok,
    wrap_truncated,
)
from .models import SCOPE_FIELDS, CapabilitySpec
from .paging import ENVELOPE_ITEM_LIMIT, INLINE_BUDGET, limit_warnings, page_policy
from .same_mark_definitions import SOURCE_IN_PLACE, SOURCE_TABLE, column_definitions, slab_definitions

# --------------------------------------------------------------------------- constants

COLUMN_EXTRACTOR_ID = "extract.column_extractor"
SLAB_EXTRACTOR_ID = "extract.slab_extractor"
CAPABILITY_VERSION = "1.0.0"

COLUMN_INSTANCE_KIND = "column_instance"
SCHEDULE_ROW_KIND = "schedule_row"
COLUMN_COVERAGE_KIND = "column_extraction_coverage"
SLAB_FIELD_KIND = "slab_field"
SLAB_PANEL_KIND = "slab_panel"
SLAB_INSTANCE_KIND = "slab_instance"
SLAB_COVERAGE_KIND = "slab_extraction_coverage"
COLUMN_FACT_KINDS = (COLUMN_INSTANCE_KIND, SCHEDULE_ROW_KIND, COLUMN_COVERAGE_KIND, CROSS_SHEET_VALUE_KIND)
SLAB_FACT_KINDS = (SLAB_FIELD_KIND, SLAB_PANEL_KIND, SLAB_INSTANCE_KIND, SLAB_COVERAGE_KIND, CROSS_SHEET_VALUE_KIND)

COLUMN_RESULT_KINDS = ("instances", "types", "schedule_rows")
SLAB_RESULT_KINDS = ("fields", "panels", "instances")
SLAB_CLASSIFICATIONS = ("slab", "void", "unresolved")

PAGE_LIMIT_DEFAULT = 20
PAGE_LIMIT_MAX = ENVELOPE_ITEM_LIMIT
PANEL_GEOMETRY_LIMIT_MAX = 30
FACT_REFS_MAX = ENVELOPE_ITEM_LIMIT
EMITTED_REFS_MAX = EMITTED_REF_LIMIT
ELEVATION_TOLERANCE_M = 0.001
PLACEMENT_MIN_IOU = 0.5
PANEL_CARD_DEFAULTS = {"thickness_basis": "sheet_note_default", "top_basis": "sheet_note_default"}
CONFLICTS_PER_PAGE = 5
LISTED_PER_WARNING = 5
SOURCE_TEXT_MAX = 40
CARD_HANDLES_MAX = 8
UNDETERMINED_LISTED = 20
OVERLAPPING_REFS_LISTED = 3
GAPS_LISTED = 20
GAP_CANDIDATES_LISTED = 2
CROSS_TEXT_MAX = 80
DEFINITION_SEGMENTS_LISTED = 12
# GroundFact requires a source revision; member facts carry this constant so that only a
# change of their own value gives a new revision (the sheet revision is on coverage facts).
MEMBER_SOURCE_REVISION = "sheet-revision-on-coverage-fact"

LEVEL_ALIAS_TASK = "structure.level_alias"
SLAB_NOTE_CLAUSE_TASK = "structure.slab_note_clause"
ASSIST_TOOL = "assist.resolve"
ASSISTED_NOTE = "模型辅助提案，不是图纸事实"
# What a page with something a task would read says while the project has that task switched off
TASK_OFF_TEXT = {
    LEVEL_ALIAS_TASK: "本项目未开启名称标高的模型辅助，这些名称保持未解。",
    SLAB_NOTE_CLAUSE_TASK: "本项目未开启板说明条款的模型辅助，这些条款保持未解析。",
}
RUNNING_ELSEWHERE = "running_elsewhere"  # a job another process of the project runs (assist jobs)
# A1 units (assist_tasks UNIT_SCHEDULE_ROW / UNIT_TITLE_BLOCK): a schedule row's end, a view title's end
LEVEL_UNIT_ROW = "schedule_row"
LEVEL_UNIT_TITLE = "title_block"
ELEVATION_KIND_TEXT = {"architectural": "建筑标高", "structural": "结构标高"}
RETIRED_REASON = "not_read_by_the_current_extraction"
WORLD_FRAME = "wcs"

COLUMN_FAILURE_MODES = (
    "invalid_input", "precondition_missing", "no_column_marks_on_sheet", "unit_unresolved", "grid_unresolved",
)
SLAB_FAILURE_MODES = (
    "invalid_input", "precondition_missing", "no_slab_definition_on_sheet", "no_slab_field_on_sheet",
    "subview_grid_unresolved", "unit_unresolved",
)

_JSON_SCHEMA = "https://json-schema.org/draft/2020-12/schema"
_COLUMN_VIEW_TYPES = frozenset({"column_plan", "column_schedule"})
_UNREADABLE_TEXT = {
    "SheetCorrupt": "编译产物损坏",
    "SheetNotFound": "编译产物缺失",
    "entities_missing": "编译产物缺失：实体文件或整个图目录不在磁盘上，图目录清单里仍有这张图",
    "entities_missing_indexed": "编译产物缺失：实体文件不在磁盘上，图目录清单里查不到这张图，但它的图索引还在",
    "entities_missing_unchecked": "编译产物缺失：实体文件或整个图目录不在磁盘上，图目录清单读取出错，不能断定这张图已删除",
}
# What an unreadable sheet may hold when Ground has no reading of it (``_possible_sources``).
_SCHEDULE_TITLE = re.compile(r"柱.*表")
_FOUNDATION_TITLE = re.compile(r"筏板|承台|底板|防水板|基础(?!顶)")
_PEER_NOTE = "peer_sheet_unreadable:"
_KIND_NOUNS = {
    "column_instance": "根柱实例",
    "schedule_row": "条柱表行",
    "column_extraction_coverage": "条柱覆盖记录",
    "slab_field": "个板视图",
    "slab_panel": "个区格",
    "slab_instance": "块标注板",
    "slab_extraction_coverage": "条板覆盖记录",
    CROSS_SHEET_VALUE_KIND: "条跨图取值",
}
# Cross-sheet completion (docs/cross-sheet-completion-design.md §5.3, §5.4): what the cards and
# data.gaps call a gap's attribute, status, reasons and subject.
_CROSS_PROPERTY_LABELS = {
    "material.concrete.grade": "混凝土强度等级",
    "durability.impermeability_grade": "抗渗等级",
    "cushion.concrete.grade": "垫层混凝土强度等级",
    "cushion.thickness_mm": "垫层厚度",
    "thickness_mm": "板厚",
    "top_elevation_m": "板面标高",
    "elevation_range.lower": "标高段下端",
    "elevation_range.upper": "标高段上端",
    "section": "截面",
    "reinforcement": "配筋",
    "mark": "编号",
    "grid": "轴号",
    "unit_factor": "绘图比例",
    "reference": "引用的图",
}
_GAP_STATUS_TEXT = {
    STATUS_CANDIDATES: "有可能相关的说法，适用范围未核实，未采用",
    STATUS_NOT_STATED: "按已登记的规则查过本套图，没有写明",
    STATUS_NOT_IN_SET: "要看的图不在本套结构图内",
    STATUS_UNRESOLVED: "规则未能判断，不等于图纸没有",
}
_GAP_REASON_TEXT = {
    "scope_member_mismatch": "构件不符",
    "scope_level_mismatch": "标高范围不符",
    "scope_axis_mismatch": "轴线范围不符",
    "scope_part_mismatch": "部位不符",
    "kind_mismatch": "取值性质不符（建筑标高、区间等）",
    "qualifier_not_accepted": "带限定词",
    "value_ambiguous_in_evidence": "原文取值不明确",
    "conflicts_with_deterministic": "与本图读到的值不同",
    "restricted_elsewhere": "限定用于别处",
    "undecidable": "适用范围无法核实",
    "reader_value_differs": "与本图读到的值不同",
    "statements_disagree": "各处说法不一",
    "restricted_value_also_stated_for_subject": "限定说法与本构件的说法并存",
    "name_has_several_numbers": "同一名称在各图写的数值不同",
    "no_identical_name_with_number": "只有名称相近的标高",
    "same_suffix_other_name": "名称相近的另一个标高",
    "same_number_structural_level_elsewhere": "别处同数值的结构标高",
    "room_label_on_other_sheet": "别的图上有这个房间名，范围未核实",
    "only_restricted_elsewhere": "只有限定用于别处的说法",
    "no_statement_in_set": "没有找到写明的说法",
    "name_never_written_with_number": "没有图写出这个名称对应的标高数值",
    "named_document_not_in_set": "引用的文件不在本套图内",
    "room_not_labelled_in_set": "本套结构图没有标出这个房间",
    "no_cross_sheet_lookup": "这是本图文字的归属或解析问题，别的图补不了",
    "lookup_not_in_first_batch": "这类缺口暂不跨图查找",
    "no_registered_rule": "没有可用的跨图规则",
    "conflict_without_two_values": "本图写法不一，但读不出两个取值",
    "no_level_name": "没有可查的标高名称",
    "index_without_skeleton": "缺少项目标高表，无法查",
    "range_value_kept": "取值写成区间，保持原样",
    "not_a_room_scope": "不是房间范围，无法跨图定位",
    "index_without_room_labels": "本套图没有可查的房间名",
}
_SUBJECT_NOUNS = {
    "column_instance": ("柱", "根"),
    "column_schedule_row": ("柱表行", "行"),
    "marked_slab": ("编号板", "块"),
    "slab_panel": ("板区格", "个"),
    "slab_field": ("板说明", "条"),
    "slab_plan_view": ("板平面", "个"),
    "column_plan_view": ("柱平面", "个"),
    "statement": ("说明", "条"),
}
_NEED_TARGETS = {"column_schedule": "柱表中对应的行"}
# The ``text`` of a value names its attribute shorter; the full label is on its property.
_CROSS_SHORT_LABELS = {"material.concrete.grade": "混凝土", "cushion.concrete.grade": "垫层混凝土"}
_DEFINITION_SOURCE_TEXT = {"table": "柱表", "in_place": "原位标注"}
_ROLE_TEXT = {"source": "取值来源", "conflicting": "不同说法", "overridden_default": "被覆盖的默认值", "related": "相关说法"}
_APPLICABILITY_TEXT = {"applies": "适用", "restricted_elsewhere": "限定用于别处", "unknown": "适用范围未核实"}
_CROSS_FLAG_TEXT = {
    "corroborated": "多张图写法一致",
    "thin_segment": "分段里有一段不足 0.5 m，请核对分段",
    "related_value_differs": "另有相关说法取值不同，未采用",
    "label_value_differs": "另有标注取值不同，未采用",
}
_RETIRED_KEYS = frozenset({"publication_status", "retired", "retired_reason"})
_RETIRED_VALUE = {"publication_status": "withdrawn", "retired": True, "retired_reason": RETIRED_REASON}
_METRES = re.compile(r"(?:[+-]|±)?\d+(?:\.\d+)?(?:m|米)?")
_CLAUSE_ELEVATION = re.compile(r"(?<![\d.])[-+]?\d{1,3}\.\d{2,3}(?![\d.])")
# A clause whose elevation is relative (H-0.050, 比楼面低), architectural, a range or written
# with full-width digits or signs does not state one absolute structural elevation.
_CLAUSE_UNCERTAIN = re.compile(r"[A-Za-z]\s*[-+]?\s*\d|建筑|相对|比|低|降|升|高于|抬高|下沉|上翻|以上|以下|[~～０-９－＋．]")
_ORDINAL_VIEW_KEY = re.compile(r"#\d+$")

_PAGE_NOTE = (
    f"每页 limit 默认 {PAGE_LIMIT_DEFAULT} 条、最多 {PAGE_LIMIT_MAX} 条，超出按 {PAGE_LIMIT_MAX} 返回，翻页用 page；"
    f"fact_refs 每次最多 {FACT_REFS_MAX} 个，超出只展开前 {FACT_REFS_MAX} 个"
)
COLUMN_EXTRACTOR_PURPOSE = (
    "read structural columns from the column plans and column schedules: column instances "
    "(outline, mark, section in mm, axis position, level range, agreement with the schedule), "
    "schedule rows and column types; writes column_instance / schedule_row facts whose fact_ref "
    "evidence tools can box on the drawing; " + _PAGE_NOTE
)
SLAB_EXTRACTOR_PURPOSE = (
    "read slabs from the slab plans and the foundation sheets: sheet-note defaults and exceptions "
    "(thickness, top elevation), slab panels between beams (slab / void / unresolved with cues, "
    "thickness, top elevation, rebar texts) and marked slabs such as rafts across sheets; writes "
    "slab_field / slab_panel / slab_instance facts whose fact_ref evidence tools can box on the "
    "drawing; " + _PAGE_NOTE
)

_LIMIT_PROPERTY = {
    "type": "integer", "minimum": 1,
    "description": f"每页默认 {PAGE_LIMIT_DEFAULT} 条、最多 {PAGE_LIMIT_MAX} 条，超出按 {PAGE_LIMIT_MAX} 返回",
}
_FACT_REFS_PROPERTY = {
    "type": "array",
    "items": {"type": "string", "minLength": 1},
    "uniqueItems": True,
    "description": (
        f"只展开这些事实（本工具返回过的 fact_ref），最多 {FACT_REFS_MAX} 个；给了就忽略 mark、标高等过滤条件和翻页参数，"
        "这些事实所在的图不在 drawing_ids 里也照样展开"
    ),
}
COLUMN_EXTRACTOR_INPUT_SCHEMA: dict[str, Any] = {
    "$schema": _JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": [DRAWING_IDS_FIELD],
    "properties": {
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"要读的柱平面图或柱表图，必填，1～{DRAWING_IDS_MAX} 张：写 ui.catalog.sheets 的 drawing_id（如 582E3），"
            "标题栏图号（如 10/33）也认；每张图的柱各自成组，本图柱号对应的柱表行和取自说明的值照常带上，"
            "其他图的柱不返回，看更多图就分批调用"
        ),
        "mark": {"type": "string", "minLength": 1, "description": "柱号，按规范化编号精确匹配（KZ-1 不匹配 KZ-10）"},
        "elevation_m": {
            "type": "number",
            "description": "只要标高范围包含该值（米，容差 1 mm）的柱实例、柱类型或柱表行",
        },
        "level": {
            "type": "string", "minLength": 1,
            "description": "标高名称端点，如 基础顶面、主屋面；按名称精确比较，不合并写法不同的名称；查询范围内没有这个名称时，警告里列出已有的名称",
        },
        "result_kind": {
            "type": "string", "enum": list(COLUMN_RESULT_KINDS),
            "description": "instances（默认，平面上的每根柱）| types（柱号 × 标高段）| schedule_rows（柱表行）",
        },
        "include_geometry": {"type": "boolean", "description": "默认 false；true 时附轮廓点串（bbox 与轴号总会给出）"},
        "fact_refs": _FACT_REFS_PROPERTY,
        "page": {"type": "integer", "minimum": 1},
        "limit": _LIMIT_PROPERTY,
    },
}
SLAB_EXTRACTOR_INPUT_SCHEMA: dict[str, Any] = {
    "$schema": _JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": [DRAWING_IDS_FIELD],
    "properties": {
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"要读的板平面图或基础图，必填，1～{DRAWING_IDS_MAX} 张：写 ui.catalog.sheets 的 drawing_id（如 239FD），"
            "标题栏图号（如 19/33）也认；每张图的板各自成组，出现在本图的编号板和取自说明的值照常带上，"
            "其他图的板不返回，看更多图就分批调用"
        ),
        "mark": {"type": "string", "minLength": 1, "description": "板号（图上标注的板编号），按规范化编号精确匹配"},
        "elevation_m": {"type": "number", "description": "只要板面标高为该值（米，容差 1 mm；区间则包含该值）的结果"},
        "result_kind": {
            "type": "string", "enum": list(SLAB_RESULT_KINDS),
            "description": "fields（默认，每个板平面的说明默认值与例外）| panels（板区格）| instances（有编号的板）",
        },
        "classification": {
            "type": "string", "enum": list(SLAB_CLASSIFICATIONS),
            "description": "只用于 panels：slab | void | unresolved",
        },
        "include_geometry": {
            "type": "boolean",
            "description": f"默认 false；true 时附轮廓点串（bbox 与轴线区间总会给出），此时板区格每页最多 {PANEL_GEOMETRY_LIMIT_MAX} 条",
        },
        "fact_refs": _FACT_REFS_PROPERTY,
        "page": {"type": "integer", "minimum": 1},
        "limit": _LIMIT_PROPERTY,
    },
}

_OBJECT_LIST = {"type": "array", "items": {"type": "object"}}
COLUMN_SLAB_DATA_PROPERTIES: dict[str, Any] = {
    **EXTRACT_DATA_PROPERTIES,
    "result_kind": {"type": "string"},
    "counts": {"type": "object"},
    "conflicts": _OBJECT_LIST,
    "assist": {"type": "object"},
    "drawings": {"type": "object"},
    "missing_refs": _OBJECT_LIST,
    "unexpanded_refs": {"type": "array", "items": {"type": "string"}},
    "elevation_undetermined": {"type": "object"},
    "gaps": _OBJECT_LIST,
    "cross_sheet_values": _OBJECT_LIST,
    "same_mark_definitions": _OBJECT_LIST,
    "write": {"type": "object"},
}
COLUMN_SLAB_OUTPUT_SCHEMA = envelope_output_schema(COLUMN_SLAB_DATA_PROPERTIES)


def _spec(capability_id: str, purpose: str, input_schema: Mapping[str, Any], failure_modes: Sequence[str]) -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=capability_id,
        version=CAPABILITY_VERSION,
        category="deterministic_extract",
        discipline="structure",
        purpose=purpose,
        input_schema=input_schema,
        output_schema=COLUMN_SLAB_OUTPUT_SCHEMA,
        scopes=tuple(sorted(SCOPE_FIELDS)),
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
        failure_modes=tuple(failure_modes),
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=page_policy(PAGE_LIMIT_MAX),
    )


def column_extractor_spec() -> CapabilitySpec:
    """The catalog spec of ``extract.column_extractor`` (wiring: register with the executor)."""

    return _spec(COLUMN_EXTRACTOR_ID, COLUMN_EXTRACTOR_PURPOSE, COLUMN_EXTRACTOR_INPUT_SCHEMA, COLUMN_FAILURE_MODES)


def slab_extractor_spec() -> CapabilitySpec:
    """The catalog spec of ``extract.slab_extractor``."""

    return _spec(SLAB_EXTRACTOR_ID, SLAB_EXTRACTOR_PURPOSE, SLAB_EXTRACTOR_INPUT_SCHEMA, SLAB_FAILURE_MODES)


# --------------------------------------------------------------------------- assist overlay


@runtime_checkable
class AssistOverlayReader(Protocol):
    """Read-only access to stored, verified assist proposals (architecture §6.4).

    ``read(task_id, scope)`` returns the verified items of the live proposals of
    ``task_id`` for ``scope`` (``{"project_ref": …}``, plus ``"drawing_id"`` for
    ``structure.slab_note_clause``); it never calls a model. Every item carries
    ``assist_ref`` (the proposal record id). An optional ``enabled`` attribute set to
    False reports the overlay as switched off; an optional ``task_enabled(task_id)``
    returning False reports that task as switched off for the project: it reads
    ``disabled``, no hint points at ``assist.resolve`` for it, and a page with what it would
    read says so (``TASK_OFF_TEXT``). An optional ``job(task_id, scope)`` gives
    the ``job`` block of the task's background run on ``scope`` while it is queued or
    running, in ``assist.resolve``'s shape (``{"state": "running", "reason":
    "running_elsewhere"}`` while another process of the project runs it), else None: the
    call then reads ``running`` and points nowhere, the results come with a later call.

    Items understood here:

    * ``structure.level_alias`` — an A1 payload ``{"assist_ref", "unit", "drawing_id",
      "view_key"?, "handles", "end"?, "name", "value_m" | "value_text", "elevation_kind"?,
      "axis_from"?, "axis_to"?, "zone"?, "mark_key"?, "kind_statements"?}``, or one item
      with ``"bindings": [...]`` of such fields. It holds where it says, never by its name
      alone (``_level_bindings``). ``value_m`` as a number is metres;
      ``value_text`` (or a ``value_m`` given as text) must say metres: a decimal point
      (``22.500``, ``-0.050``, ``±0.000``) or the unit (``22.5m``, ``50米``). A bare integer
      text such as ``50`` could be millimetres and is dropped, as is ``-50mm`` (``_number``).
    * ``structure.slab_note_clause`` — ``{"assist_ref", "drawing_id", "view_key"?, "quantity"
      (top_elevation_m | thickness_mm | other), "value_text" | "value", "scope_kind", "scope_texts",
      "clause_text"?, "handles"?}``, listed with the field's exceptions (never applied to panels).
    """

    def read(self, task_id: str, scope: Mapping[str, Any]) -> Sequence[Mapping[str, Any]]: ...


@dataclass
class _Assist:
    """What the overlay gave for one task in one call: ``disabled`` (``off``: the overlay is
    on but the project has this task switched off); ``not_run`` (nothing stored, or the read
    failed); ``stored`` (items, whether this page uses them or not); ``running`` (its
    background job is queued or running: ``job`` is that job's block)."""

    status: str
    items: tuple[Mapping[str, Any], ...] = ()
    warning: str | None = None
    failed: bool = False
    job: Mapping[str, Any] | None = None
    off: bool = False


def _read_assist(reader: AssistOverlayReader | None, task_id: str, scope: Mapping[str, Any]) -> _Assist:
    if reader is None or getattr(reader, "enabled", True) is False:
        return _Assist("disabled")
    if _task_off(reader, task_id):
        return _Assist("disabled", off=True)
    try:
        raw = reader.read(task_id, dict(scope))
    except Exception:  # an overlay failure must never fail the deterministic result
        return _Assist(
            "not_run", warning="assist_unavailable：读取已存的辅助提案失败，本次结果只含确定性内容。", failed=True,
        )
    items = tuple(
        item for item in (raw or ())
        if isinstance(item, Mapping) and str(item.get("assist_ref") or "").strip()
    )
    job = _running_job(reader, task_id, scope)
    if job is not None:
        return _Assist("running", items, job=job)
    return _Assist("stored" if items else "not_run", items)


def _running_job(reader: Any, task_id: str, scope: Mapping[str, Any]) -> dict[str, Any] | None:
    """The ``job`` block of the task's background run on ``scope`` while it runs; None when
    it does not, or when the reader cannot tell (the call then reads as it would without)."""

    job = getattr(reader, "job", None)
    if not callable(job):
        return None
    try:
        block = job(task_id, dict(scope))
    except Exception:  # an overlay failure must never fail the deterministic result
        return None
    return dict(block) if isinstance(block, Mapping) and block else None


def _task_off(reader: Any, task_id: str) -> bool:
    """Whether the overlay says the project has ``task_id`` switched off; a reader that
    cannot tell, or fails to, leaves it on (the call reads as it would without)."""

    enabled = getattr(reader, "task_enabled", None)
    if not callable(enabled):
        return False
    try:
        return enabled(task_id) is False
    except Exception:  # an overlay failure must never fail the deterministic result
        return False


def _job_block(blocks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """One ``job`` block in ``assist.resolve``'s shape: a single job's as it is; several
    counted, with their summed progress, ``running_elsewhere`` (how many another process
    runs) and the longest ``eta_s``."""

    if len(blocks) == 1:
        return dict(blocks[0])
    own = [block for block in blocks if block.get("reason") != RUNNING_ELSEWHERE]
    elsewhere = len(blocks) - len(own)
    found: dict[str, Any] = {
        "jobs": len(blocks),
        "state": "running" if elsewhere or any(block.get("state") == "running" for block in own) else "queued",
        "done": sum(int(block.get("done") or 0) for block in own),
        "total": sum(int(block.get("total") or 0) for block in own),
    }
    if elsewhere:
        found[RUNNING_ELSEWHERE] = elsewhere
    etas = [block["eta_s"] for block in own if isinstance(block.get("eta_s"), (int, float))]
    if etas:
        found["eta_s"] = int(round(max(etas)))
    return found


def _running_text(job: Mapping[str, Any]) -> str:
    """The warning while ``job`` (a ``_job_block``) runs, its progress in ``assist.resolve``'s
    words but without a countdown: nothing is worth waiting for here. The codes stay in
    ``data.assist``."""

    elsewhere = int(job.get(RUNNING_ELSEWHERE) or (job.get("reason") == RUNNING_ELSEWHERE))
    own = int(job.get("jobs") or 1) - elsewhere
    total = int(job.get("total") or 0)
    parts = [f"{own} 个任务" + (f"，模型请求 {int(job.get('done') or 0)}/{total}" if total else "")] if own > 0 else []
    if elsewhere:
        parts.append(f"{elsewhere} 个由本项目的另一进程在判读")
    return (
        f"模型判读正在后台进行（{'；'.join(parts)}）；本页只叠加了已存的结果，"
        "不必等待，也不必为此再调模型辅助判读，之后再查本工具即可看到新结果。"
    )


class _AssistLedger:
    """Collects what the overlay contributed to the returned page.

    ``default`` is the status when no task was read in this call: ``not_run`` when an
    overlay reader is wired, ``disabled`` when none is or the tool's task is switched off
    (``_overlay_default``). The status is ``running`` while a background job of a task read
    here runs (with its ``job`` block), else ``applied`` when the page shows a proposal,
    ``not_run`` when a task read here has nothing stored, ``not_applicable`` when what is
    stored concerns nothing on the page, ``disabled`` when every task read here is off.
    """

    def __init__(self, *reads: _Assist, default: str = "disabled") -> None:
        self.reads = list(reads)
        self.default = default
        self.used_for: list[str] = []
        self.refs: list[str] = []

    def add(self, read: _Assist) -> _Assist:
        self.reads.append(read)
        return read

    def use(self, purpose: str, ref: str) -> None:
        if purpose not in self.used_for:
            self.used_for.append(purpose)
        if ref and ref not in self.refs:
            self.refs.append(ref)

    def block(self) -> dict[str, Any]:
        statuses = {read.status for read in self.reads}
        jobs = [read.job for read in self.reads if read.job]
        if jobs:
            status = "running"
        elif self.refs:
            status = "applied"
        elif "not_run" in statuses:
            status = "not_run"
        elif "stored" in statuses:
            status = "not_applicable"
        elif statuses:
            status = "disabled"
        else:
            status = self.default
        block = {"status": status, "used_for": list(self.used_for), "proposal_refs": list(self.refs)}
        if jobs:
            block["job"] = _job_block(jobs)
        return block

    def can_suggest(self) -> bool:
        """An assist.resolve hint helps only when the overlay is wired, has nothing yet, did
        not fail and no job of it is running."""

        return self.block()["status"] == "not_run" and not any(read.failed for read in self.reads)

    def task_off(self) -> bool:
        """Whether a task read here is switched off for the project (``_Assist.off``)."""

        return any(read.off for read in self.reads)

    def warnings(self) -> list[str]:
        found = [read.warning for read in self.reads if read.warning]
        jobs = [read.job for read in self.reads if read.job]
        if jobs:
            found.append(_running_text(_job_block(jobs)))
        if self.refs:
            found.append(
                "contains_llm_assisted_items：本页部分字段来自已校验的辅助提案"
                "（provenance 为 llm_assisted，带 assist_ref），不是图纸确定性事实。"
            )
        return list(dict.fromkeys(found))


def _number(value: Any) -> float | None:
    """Metres from a number, or from a text that says metres: with a decimal point (``22.500``,
    ``-0.050``, ``±0.000``) or the unit (``22.5m``, ``50米``). None for anything else: a bare
    integer text (``50``, which could be millimetres) or another unit (``-50mm``)."""

    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    text = "".join(str(value or "").split())
    if not _METRES.fullmatch(text) or not ("." in text or text.endswith(("m", "米"))):
        return None
    parsed = float(text.lstrip("±").removesuffix("m").removesuffix("米"))
    if text.startswith("±") and parsed != 0:
        return None
    return parsed


@dataclass(frozen=True)
class _LevelBinding:
    """The value one A1 proposal gives a level name, and where it holds (``_level_bindings``)."""

    name: str
    value_m: float
    assist_ref: str
    unit: str
    drawing_id: str
    handles: frozenset[str]
    view_key: str | None = None
    end: str | None = None
    axis_from: str | None = None
    axis_to: str | None = None
    zone: str | None = None
    mark_key: str | None = None
    elevation_kind: str | None = None
    kind_statement: str | None = None


def _level_bindings(items: Iterable[Mapping[str, Any]]) -> dict[str, list[_LevelBinding]]:
    """Name key → the bindings the A1 items give that name, each holding where its unit says:
    a ``schedule_row`` binding on the row of ``drawing_id`` whose elevation text is one of
    ``handles`` (``_LevelAssist.row_ends``), and through that row on the columns it binds
    inside its axis range; a ``title_block`` binding on the columns drawn under that title of
    ``drawing_id`` (``handles``, else ``view_key``) inside its zone and axis range. An item
    that names neither a row nor a title of a drawing holds nowhere: a name is never bound
    by its wording alone (28/33's 屋面 22.500 is not every drawing's 屋面)."""

    found: dict[str, list[_LevelBinding]] = {}
    for item in items:
        names = item.get("names") if isinstance(item.get("names"), (list, tuple)) else [item.get("name")]
        bindings = item.get("bindings") if isinstance(item.get("bindings"), (list, tuple)) else [{}]
        for extra in bindings:
            if not isinstance(extra, Mapping):
                continue
            binding = {**item, **extra}
            value = _number(binding.get("value_m", binding.get("value_text")))
            unit, drawing = binding.get("unit"), _text(binding.get("drawing_id"))
            handles = frozenset(str(handle).strip() for handle in binding.get("handles") or () if str(handle).strip())
            if value is None or unit not in (LEVEL_UNIT_ROW, LEVEL_UNIT_TITLE) or not drawing:
                continue
            if not handles and (unit == LEVEL_UNIT_ROW or not _text(binding.get("view_key"))):
                continue
            statements = [s for s in binding.get("kind_statements") or () if isinstance(s, Mapping) and s.get("text")]
            for name in names:
                key = level_name_key(str(name or ""))
                if not key:
                    continue
                found.setdefault(key, []).append(_LevelBinding(
                    name=str(name),
                    value_m=value,
                    assist_ref=str(binding.get("assist_ref") or "").strip(),
                    unit=str(unit),
                    drawing_id=drawing,
                    handles=handles,
                    view_key=_text(binding.get("view_key")),
                    end=_text(binding.get("end")),
                    axis_from=_text(binding.get("axis_from")),
                    axis_to=_text(binding.get("axis_to")),
                    zone=_text(binding.get("zone")),
                    mark_key=_text(binding.get("mark_key")),
                    elevation_kind=_text(binding.get("elevation_kind")),
                    kind_statement="；".join(
                        f"{s.get('formal_number')}：{s['text']}" if s.get("formal_number") else str(s["text"])
                        for s in statements
                    ) or None,
                ))
    return found


def _text(value: Any) -> str | None:
    return str(value).strip() or None if value is not None else None


@dataclass(frozen=True)
class _Pick:
    """What the bindings holding for one level end say: one value, or ``ambiguous`` when
    they differ in the value or in its kind (建筑 / 结构标高)."""

    bindings: tuple[_LevelBinding, ...]
    ambiguous: bool

    @property
    def refs(self) -> list[str]:
        return list(dict.fromkeys(binding.assist_ref for binding in self.bindings if binding.assist_ref))


def _pick_binding(bindings: Sequence[_LevelBinding]) -> _Pick | None:
    """None without bindings. Bindings that disagree on the value or on its kind are
    ambiguous and none of them is applied: an architectural number is never taken for a
    structural one (cross-sheet decision 4), nor the first of several for the rest."""

    if not bindings:
        return None
    return _Pick(tuple(bindings), ambiguous=_disagree(bindings))


def _disagree(bindings: Iterable[_LevelBinding]) -> bool:
    return len({(round(binding.value_m, 3), binding.elevation_kind) for binding in bindings}) > 1


def _axis_order(label: str | None) -> float | None:
    """A sortable position for a plain axis label (``7``, ``C``); None for anything else."""

    text = str(label or "").strip().upper()
    if text.isdigit():
        return float(text)
    if len(text) == 1 and text.isalpha():
        return float(ord(text) - ord("A") + 1)
    return None


def _same_axis_family(axis: str | None, reference: str | None) -> bool:
    return str(axis or "").strip().isdigit() == str(reference or "").strip().isdigit()


def _zone_ranges(zone: str | None) -> list[tuple[str | None, str | None]]:
    """``9-10/A-G`` → ``[("9", "10"), ("A", "G")]``; a part that is not a plain range gives
    ``(None, None)``, which holds for no column."""

    ranges: list[tuple[str | None, str | None]] = []
    for part in str(zone or "").split("/"):
        labels = [label.strip() for label in re.split(r"[-–~～]", part.strip())]
        if len(labels) == 1 and labels[0]:
            labels = labels * 2
        ranges.append((labels[0], labels[1]) if len(labels) == 2 and all(labels) else (None, None))
    return ranges if zone else []


def _holds_at(binding: _LevelBinding, grid: Mapping[str, Any] | None) -> bool:
    """Whether a column on ``grid`` stands inside the binding's axis range and zone (a binding
    with neither holds wherever its unit is); a column without plain axis labels does not."""

    ranges = _zone_ranges(binding.zone)
    if binding.axis_from or binding.axis_to:
        ranges.append((binding.axis_from, binding.axis_to))
    axes = ((grid or {}).get("x_axis"), (grid or {}).get("y_axis"))
    for first, last in ranges:
        low, high = _axis_order(first), _axis_order(last)
        if low is None or high is None or not _same_axis_family(first, last):
            return False
        low, high = min(low, high), max(low, high)
        if not any(
            axis is not None and _same_axis_family(axis, first)
            and (position := _axis_order(axis)) is not None and low <= position <= high
            for axis in axes
        ):
            return False
    return True


def _by_axes(pick: _Pick) -> list[_Pick] | None:
    """A disagreeing ``pick`` whose bindings each hold on an axis range of one axis family,
    no two ranges sharing an axis, as one agreeing pick per range in axis order: what a card
    without a place (a row, a type) lists by range. None when a binding holds without such a
    range or in a zone, or when two ranges meet or a range disagrees within."""

    ranges: dict[tuple[float, float], list[_LevelBinding]] = {}
    families: set[bool] = set()
    for binding in pick.bindings:
        low, high = _axis_order(binding.axis_from), _axis_order(binding.axis_to)
        if binding.zone or low is None or high is None or not _same_axis_family(binding.axis_from, binding.axis_to):
            return None
        families.add(str(binding.axis_from).strip().isdigit())
        ranges.setdefault((min(low, high), max(low, high)), []).append(binding)
    spans = sorted(ranges)
    if len(families) != 1 or len(spans) < 2 or any(later[0] <= earlier[1] for earlier, later in zip(spans, spans[1:])):
        return None
    if any(_disagree(ranges[span]) for span in spans):
        return None
    return [_Pick(tuple(ranges[span]), ambiguous=False) for span in spans]


class _LevelAssist:
    """The A1 (``structure.level_alias``) proposals of one call, placed where they hold: a
    schedule row's end by the row's elevation text, the columns that row binds inside the
    binding's axis range, a column's own end by its view title. Never by a name alone, and
    only on ends the rules left unresolved. Pure: a card records what it shows
    (``_assisted_entries``)."""

    def __init__(self, items: Iterable[Mapping[str, Any]], build: Any) -> None:
        self.bindings = _level_bindings(items)
        self.build = build
        self._rows: dict[str, list[tuple[str, str, _Pick]]] = {}

    def __bool__(self) -> bool:
        return bool(self.bindings)

    def row_ends(self, key: str, value: Mapping[str, Any]) -> list[tuple[str, str, _Pick]]:
        """``(end, name, pick)`` of a schedule row's unresolved ends a row binding names."""

        if key in self._rows:
            return self._rows[key]
        found: list[tuple[str, str, _Pick]] = []
        drawing = value.get("drawing_id")
        level = value.get("elevation") or {}
        texts = set(level.get("handles") or ()) or set(value.get("handles") or ())
        for end, name in _open_ends(level, self.build.scope(drawing)):
            pick = _pick_binding([
                binding for binding in self.bindings.get(level_name_key(name), ())
                if binding.unit == LEVEL_UNIT_ROW and binding.drawing_id == drawing and binding.handles & texts
                and binding.end in (None, end) and binding.mark_key in (None, value.get("mark_key"))
            ])
            if pick is not None:
                found.append((end, name, pick))
        self._rows[key] = found
        return found

    def own_ends(self, value: Mapping[str, Any]) -> list[tuple[str, str, _Pick]]:
        """``(end, name, pick)`` of a column's unresolved ends (its view title's) that a title
        binding of its drawing names for where the column stands."""

        found: list[tuple[str, str, _Pick]] = []
        drawing = value.get("drawing_id")
        level = value.get("elevation_range") or {}
        titles = set(level.get("handles") or ())
        for end, name in _open_ends(level, self.build.scope(drawing)):
            pick = _pick_binding([
                binding for binding in self.bindings.get(level_name_key(name), ())
                if binding.unit == LEVEL_UNIT_TITLE and binding.drawing_id == drawing
                and (binding.handles & titles if binding.handles else binding.view_key == value.get("view_key"))
                and binding.end in (None, "at", end) and _holds_at(binding, value.get("grid"))
            ])
            if pick is not None:
                found.append((end, name, pick))
        return found

    def row_links(self, value: Mapping[str, Any]) -> list[tuple[Any, str, str, _Pick]]:
        """``(row fact, end, name, pick)`` for the schedule rows bound to a column (they give its
        segment's vertical range) whose ends a row binding names, kept to the bindings whose
        axis range holds the column."""

        found: list[tuple[Any, str, str, _Pick]] = []
        for link in (value.get("schedule") or {}).get("rows") or ():
            fact = self.build.by_key.get(link.get("row_key") or "")
            if fact is None or fact.kind != SCHEDULE_ROW_KIND:
                continue
            for end, name, pick in self.row_ends(fact.key, fact.value):
                held = _pick_binding([binding for binding in pick.bindings if _holds_at(binding, value.get("grid"))])
                if held is not None:
                    found.append((fact, end, name, held))
        return found

    def column_ends(self, value: Mapping[str, Any]) -> list[tuple[str, str, _Pick, list[Any]]]:
        """``(end, name, pick, rows)`` a column card shows: its own ends' title picks (no rows)
        and its rows' ends' picks (that row), judged together per end and name. Sources that
        disagree give one ambiguous pick of all their bindings, with all their rows: a card
        never shows two values for one level (``_pick_binding``)."""

        groups: dict[tuple[str, str], list[tuple[str, str, _Pick, list[Any]]]] = {}
        for end, name, pick in self.own_ends(value):
            groups.setdefault((end, level_name_key(name)), []).append((end, name, pick, []))
        for row, end, name, pick in self.row_links(value):
            groups.setdefault((end, level_name_key(name)), []).append((end, name, pick, [row]))
        found: list[tuple[str, str, _Pick, list[Any]]] = []
        for group in groups.values():
            merged = _pick_binding([binding for _, _, pick, _ in group for binding in pick.bindings])
            if len(group) > 1 and merged is not None and merged.ambiguous:
                found.append((group[0][0], group[0][1], merged, [row for *_, rows in group for row in rows]))
            else:
                found.extend(group)
        return found

    def type_ends(self, entry: Mapping[str, Any]) -> list[tuple[str, str, _Pick]]:
        """``(end, name, pick)`` of a column type's unresolved segment ends that every schedule
        row of the type leaving that end unresolved has a row binding for (their bindings
        together)."""

        shown = set(_open_ends(entry.get("elevation"), self.build.scope_of(entry.get("drawings") or ())))
        ends: dict[tuple[str, str], list[_Pick | None]] = {}
        for key in entry.get("row_keys") or ():
            fact = self.build.by_key.get(key)
            if fact is None or fact.kind != SCHEDULE_ROW_KIND:
                continue
            picks = {(end, name): pick for end, name, pick in self.row_ends(fact.key, fact.value)}
            level = fact.value.get("elevation") or {}
            for end, name in _open_ends(level, self.build.scope(fact.value.get("drawing_id"))):
                if (end, name) in shown:
                    ends.setdefault((end, name), []).append(picks.get((end, name)))
        found: list[tuple[str, str, _Pick]] = []
        for (end, name), picks in ends.items():
            if all(pick is not None for pick in picks):
                merged = _pick_binding([binding for pick in picks if pick is not None for binding in pick.bindings])
                if merged is not None:
                    found.append((end, name, merged))
        return found


def _assisted_entries(
    run: _Run, found: Iterable[tuple[str, str, _Pick, Mapping[str, Any] | None]], purpose: str, *, located: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """A card's ``assisted_levels`` and ``assist_ambiguous`` from ``(end, name, pick, fields)``,
    ``fields`` added to the entry. Each shown entry is recorded as used for ``purpose``, or for
    ``schedule_row_level`` when a column card lists it through a schedule row (``via``). A card
    with a place (``located``: a column) names each ambiguous proposal's source; one without (a
    row, a type) lists proposals that differ only by axis range one per range (``_by_axes``)."""

    shown: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    for end, name, whole, fields in found:
        fields = fields or {}
        purpose_here = "schedule_row_level" if fields.get("via") == LEVEL_UNIT_ROW else purpose
        for pick in (None if located or not whole.ambiguous else _by_axes(whole)) or [whole]:
            refs = pick.refs
            if pick.ambiguous:
                ambiguous.append(_slim({
                    "name": name,
                    "end": end,
                    "schedule_row": fields.get("schedule_row"),
                    "proposals": sorted({_proposal_text(run, binding, located) for binding in pick.bindings}),
                    "assist_refs": refs,
                }))
                continue
            binding = pick.bindings[0]
            shown.append(_slim({
                "name": name,
                "end": end,
                "value_m": _round(binding.value_m, 4),
                "elevation_kind": binding.elevation_kind,
                "kind_statement": "；".join(dict.fromkeys(b.kind_statement for b in pick.bindings if b.kind_statement)) or None,
                "axes": "、".join(dict.fromkeys(
                    f"{b.axis_from}-{b.axis_to}" for b in pick.bindings if b.axis_from and b.axis_to
                )) or None,
                "zone": "、".join(dict.fromkeys(b.zone for b in pick.bindings if b.zone)) or None,
                **fields,
                "provenance": "llm_assisted",
                "assist_ref": refs[0] if refs else None,
                "assist_refs": refs if len(refs) > 1 else None,
                "note": ASSISTED_NOTE,
            }))
            for ref in refs:
                run.ledger.use(purpose_here, ref)
    if ambiguous:
        run.warn(
            "有名称标高的模型辅助提案在数值或性质（建筑标高 / 结构标高）上不一致，已标为歧义、未套用；"
            "相应卡片列出了各条提案。"
        )
    return shown, ambiguous


def _proposal_text(run: _Run, binding: _LevelBinding, located: bool) -> str:
    said = f"{binding.value_m:.3f} {ELEVATION_KIND_TEXT.get(binding.elevation_kind or '', '性质未说明')}"
    if not located:
        return said
    source = "本图图名" if binding.unit == LEVEL_UNIT_TITLE else f"{run.number(binding.drawing_id)} 柱表行"
    return f"{source} {said}"


def _row_fields(
    run: _Run, rows: Sequence[_Fact], level: Mapping[str, Any] | None, end: str, scope: Mapping[str, Any],
) -> dict[str, Any] | None:
    """What a column card says with an end it lists through its schedule rows: the row, its
    vertical range as written, and the card's own value at that end, to set beside the row's
    (several rows when their proposals disagree)."""

    if not rows:
        return None
    if len(rows) > 1:
        return {"schedule_row": "、".join(_schedule_row_text(run, row.value) for row in rows)}
    own = _end_value(level, end, scope)
    return {
        "via": LEVEL_UNIT_ROW,
        "schedule_row": _schedule_row_text(run, rows[0].value),
        "row_elevation": rows[0].value.get("elevation_range"),
        "card_end_m": None if own is None else _round(own, 4),
    }


def _end_value(level: Mapping[str, Any] | None, end: str, scope: Mapping[str, Any]) -> float | None:
    """The value ``level`` gives its ``end``: as written, else the one the reader found for the
    end's name on the same drawing (``scope``); None without either."""

    item = (level or {}).get(end) or {}
    if item.get("value_m") is not None:
        return float(item["value_m"])
    known = scope.get(level_name_key(str(item["name"]))) if item.get("name") else None
    return float(known["value_m"]) if known and known.get("value_m") is not None else None


# --------------------------------------------------------------------------- small helpers


def _round(value: Any, digits: int = 3) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        rounded = round(value, digits)
        return 0.0 if rounded == 0 else rounded
    return value


def _box(box: Any, digits: int = 3) -> list[float] | None:
    if box is None:
        return None
    return [_round(float(item), digits) for item in box]


def _point(point: Any, digits: int = 3) -> list[float] | None:
    if point is None:
        return None
    return [_round(float(item), digits) for item in point]


def _points_text(points: Iterable[Any], digits: int = 1) -> str:
    """``"x,y x,y …"``: one string, so an outline stays one line in indent-2 JSON."""

    return " ".join(f"{_round(float(x), digits):g},{_round(float(y), digits):g}" for x, y in points)


def _pair(value: Any, digits: int = 1) -> list[Any] | None:
    if value is None:
        return None
    return [_round(float(item), digits) if item is not None else None for item in value]


def _slim(card: Mapping[str, Any]) -> dict[str, Any]:
    """Drop empty fields (None, "", [], {}) so a card carries only what was read."""

    return {key: value for key, value in card.items() if value not in (None, "", [], {}, ())}


def _handles(*groups: Iterable[Any]) -> list[str]:
    found: dict[str, None] = {}
    for group in groups:
        for handle in group or ():
            text = str(handle or "").strip()
            if text:
                found.setdefault(text, None)
    return list(found)


def _ref_key(ref: str) -> str:
    return str(ref).rsplit("@", 1)[0] if "@" in str(ref) else str(ref)


def _hex_order(handle: str | None) -> int:
    try:
        return int(str(handle or ""), 16)
    except ValueError:
        return 0


def _mark_order(key: str | None) -> tuple[str, int, str]:
    """``KZ1`` < ``KZ2`` < ``KZ10``; anything without a serial sorts after its family."""

    text = str(key or "")
    head = text.rstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ") if text[-1:].isalpha() and text[:-1][-1:].isdigit() else text
    family = head.rstrip("0123456789")
    digits = head[len(family):]
    return (family, int(digits) if digits else 1 << 30, text)


def _revision_hash(sheets: Mapping[str, str]) -> str:
    """A coverage fact's source_revision_hash: the sheets' presenter-view fingerprints plus the reader version."""

    return canonical_hash({"reader": READER_VERSION, "sheets": sorted([key, value] for key, value in sheets.items())})


def _contains(
    level: Mapping[str, Any] | None,
    value: float,
    named: Mapping[str, float],
    tolerance: float = ELEVATION_TOLERANCE_M,
) -> str:
    """``yes`` / ``no`` / ``undetermined``: does a level range (``level_range_dict``) contain ``value``?

    A named end without a number takes ``named[name key]`` when given; otherwise only
    the range order limits it.
    """

    if not level:
        return "undetermined"

    def end(item: Mapping[str, Any] | None) -> float | None:
        if not item:
            return None
        if item.get("value_m") is not None:
            return float(item["value_m"])
        key = level_name_key(item.get("name"))
        return named.get(key) if key else None

    low, high = end(level.get("lower")), end(level.get("upper"))
    if low is not None and high is not None:
        low, high = min(low, high), max(low, high)
        return "yes" if low - tolerance <= value <= high + tolerance else "no"
    if high is not None and value > high + tolerance:
        return "no"
    if low is not None and value < low - tolerance:
        return "no"
    return "undetermined"


def _level_names(level: Mapping[str, Any] | None) -> set[str]:
    names: set[str] = set()
    for side in ("lower", "upper"):
        item = (level or {}).get(side) or {}
        key = level_name_key(item.get("name"))
        if key:
            names.add(key)
    return names


def _unresolved_names(level: Mapping[str, Any] | None, scope: Mapping[str, Any]) -> list[str]:
    """Level-end names written without a number that the reader did not find numbered on the
    same drawing either (its level scope). Whether the drawing set gives the name a value
    elsewhere, or in another wording, is not known here."""

    return list(dict.fromkeys(name for _, name in _open_ends(level, scope)))


def _open_ends(level: Mapping[str, Any] | None, scope: Mapping[str, Any]) -> list[tuple[str, str]]:
    """``(end, name)`` of the ends ``_unresolved_names`` lists."""

    found: list[tuple[str, str]] = []
    for side in ("lower", "upper"):
        item = (level or {}).get(side) or {}
        name = item.get("name")
        if name and item.get("value_m") is None and level_name_key(name) not in scope:
            found.append((side, str(name)))
    return found


def _elevation_state(
    level: Mapping[str, Any] | None, value: float, scope: Mapping[str, Mapping[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    """``yes`` / ``no`` / ``undetermined`` from the numbers written in the range itself; when that
    leaves it open, ``borrowed`` / ``borrowed_no`` from the numbers the reader found for the bare
    names on the same drawing (``CrossBinding.level_scopes``), with the scope entries used."""

    state = _contains(level, value, {})
    if state != "undetermined" or not scope:
        return state, []
    numbers = {key: float(item["value_m"]) for key, item in scope.items()}
    borrowed = _contains(level, value, numbers)
    if borrowed == "undetermined":
        return state, []
    names = [
        level_name_key(item.get("name")) for item in ((level or {}).get("lower"), (level or {}).get("upper"))
        if item and item.get("value_m") is None and level_name_key(item.get("name")) in scope
    ]
    return ("borrowed" if borrowed == "yes" else "borrowed_no"), [dict(scope[key]) for key in dict.fromkeys(names)]


def _scope_levels(drawing: str, levels: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The reader's numbered names of one drawing: name key → ``{drawing_id, name, value_m, handles}``."""

    return {
        str(key): {
            "drawing_id": drawing, "name": level.name, "value_m": _round(float(level.value_m), 4),
            "handles": list(level.handles),
        }
        for key, level in levels.items()
    }


# --------------------------------------------------------------------------- project reading


@dataclass
class _Fact:
    """One Ground fact of a reading: written as-is, carded from ``value``.

    ``peers``: the unreadable sheets the scale reader named as possible peers of the unit
    factors the value rests on (``peer_sheet_unreadable``; not part of the value). ``stale``:
    for a fact answered from Ground, why it was not refreshed: the unreadable sheets it may
    depend on, or its own drawing with ``stale_reason`` ``unit_unresolved`` (see ``_write``).
    """

    kind: str
    key: str
    drawing_id: str
    value: dict[str, Any]
    revision_hash: str = MEMBER_SOURCE_REVISION
    input_keys: tuple[str, ...] = ()
    frame: str | None = WORLD_FRAME
    stale: tuple[str, ...] = ()
    peers: tuple[str, ...] = ()
    stale_reason: str = ""


@dataclass
class _Survey:
    """Every sheet of the port, loaded once per reading (strong refs only while reading).

    ``missing``: drawings the document catalogue lists that the port cannot open (no entities
    file or no directory); they are in ``ids`` and ``unreadable`` (``entities_missing``).
    """

    ids: tuple[str, ...]
    info: dict[str, dict[str, str]]
    revisions: dict[str, str]
    views: dict[str, tuple[Any, ...]]
    sheets: dict[str, Any]
    unreadable: dict[str, str]
    view_ids: dict[str, dict[str, str]] = field(default_factory=dict)
    missing: tuple[str, ...] = ()

    def number(self, drawing_id: str) -> str:
        return self.info.get(drawing_id, {}).get("number") or drawing_id

    def title(self, drawing_id: str) -> str:
        return self.info.get(drawing_id, {}).get("title") or ""

    def view_id(self, drawing_id: str, view_key: str | None) -> str | None:
        """The key a view has in fact keys and values (see ``_view_ids``)."""

        if view_key is None:
            return None
        return self.view_ids.get(drawing_id, {}).get(view_key, view_key)


@dataclass
class _CrossSheet:
    """The cross-sheet completion of one reading (docs/cross-sheet-completion-design.md §5.3).

    ``gaps``: the readers' gaps of this tool's members with the code's resolution, those a
    reader settles itself (``existing.*`` rules: schedule rows bound by mark, a borrowed unit)
    left out; ``facts``: one ``cross_sheet_value`` per gap resolved to a value or in conflict;
    ``items``: member fact key → indices into ``gaps``; ``fact_of``: gap index → its fact key.
    ``paused``: why nothing was completed (``unreadable``: a sheet that cannot be read may hold
    a statement any value would rest on; ``failed:<error>``); the values written before then
    stay as they are, neither refreshed nor retracted.
    """

    gaps: tuple[Any, ...] = ()
    facts: tuple[_Fact, ...] = ()
    items: dict[str, tuple[int, ...]] = field(default_factory=dict)
    fact_of: dict[int, str] = field(default_factory=dict)
    paused: str = ""


def _cross_sheet(
    port: Any, survey: _Survey, project_ref: str, gaps: Callable[[], Iterable[Any]], members: Callable[[Any], list[str]],
) -> _CrossSheet:
    """Resolve the gaps against the project's evidence index; ``members`` maps a gap to the fact
    keys of the members it covers (a gap covering none is left out)."""

    if survey.unreadable:
        return _CrossSheet(paused="unreadable")
    try:
        resolved = resolve_gaps(gaps(), build_project_evidence(port))
    except Exception as error:  # noqa: BLE001 - the members are read and written without it
        return _CrossSheet(paused=f"failed:{type(error).__name__}")
    kept: list[Any] = []
    facts: list[_Fact] = []
    items: dict[str, list[int]] = {}
    fact_of: dict[int, str] = {}
    keys: set[str] = set()
    for gap in resolved:
        resolution = gap.resolution
        if resolution is None or str(resolution.rule or "").startswith("existing."):
            continue
        targets = list(dict.fromkeys(members(gap)))
        if not targets:
            continue
        index = len(kept)
        kept.append(gap)
        for key in targets:
            items.setdefault(key, []).append(index)
        if resolution.value is not None and resolution.status in (STATUS_RESOLVED, STATUS_CONFLICT):
            fact = _cross_fact(gap, survey, project_ref, keys)
            facts.append(fact)
            fact_of[index] = fact.key
    return _CrossSheet(tuple(kept), tuple(facts), {key: tuple(found) for key, found in items.items()}, fact_of)


def _cross_fact(gap: Any, survey: _Survey, project_ref: str, keys: set[str]) -> _Fact:
    """A gap's ``cross_sheet_value`` fact, keyed by its subject (the gap's aggregation key and need)
    and property, so the column and slab tools never write the same key."""

    subject = gap.subject
    single = subject.refs[0].key if subject.kind in ("marked_slab", "statement") and subject.refs else ""
    parts = (subject.kind, subject.drawing_id, survey.view_id(subject.drawing_id, subject.view_key) or "", single,
             gap.need.signature(), gap.field)
    key = stable_id("ground.cross-sheet-value", project_ref, *parts)
    if key in keys:
        key = stable_id("ground.cross-sheet-value", project_ref, *parts, gap.kind)
    keys.add(key)
    return _Fact(CROSS_SHEET_VALUE_KIND, key, subject.drawing_id, _cross_value(gap, survey), frame=None)


def _cross_value(gap: Any, survey: _Survey) -> dict[str, Any]:
    """The design 5.3 value: the resolution's record, the subject, a label for boxes, and one
    occurrence per drawing of the statements that state the value (all statements when none do)."""

    value = cross_sheet_value_dict(gap.resolution.value)
    subject = gap.subject
    cited = [item for item in value["statements"] if item["role"] in ("source", "conflicting")] or value["statements"]
    occurrences: dict[str, dict[str, Any]] = {}
    for item in cited:
        place = occurrences.setdefault(item["drawing_id"], {
            "drawing_id": item["drawing_id"], "formal_number": item["formal_number"], "handles": [],
        })
        place["handles"] = list(dict.fromkeys([*place["handles"], *item["handles"]]))
    first = cited[0] if cited else {}
    members = [] if subject.kind == "slab_panel" else list(dict.fromkeys(ref.label for ref in subject.refs if ref.label))
    label = _CROSS_PROPERTY_LABELS.get(value["property"], value["property"])
    shown = value["value"] if value["status"] == "resolved" else "多处说法不一"
    value.update({
        "label": f"{label} {shown or '分段取值'}",
        "gap_kind": gap.kind,
        "subject": {
            "kind": subject.kind, "drawing_id": subject.drawing_id, "formal_number": subject.formal_number,
            "view_key": survey.view_id(subject.drawing_id, subject.view_key), "label": subject.label,
            "count": subject.count, "members": members[:UNDETERMINED_LISTED],
        },
        "source": {
            "drawing_number": first.get("drawing_id"), "formal_number": first.get("formal_number"),
            "drawing_title": survey.title(first["drawing_id"]) if first else "",
        },
        "occurrences": list(occurrences.values()),
    })
    return value


def _catalogue(port: Any) -> dict[str, dict[str, str]]:
    """Drawing id → ``{number, title}`` of every drawing the compiler's document catalogue lists
    (``drawing_catalog`` of the port's outputs root: ``documents/sheet_contexts.jsonl`` and the
    presenter-view manifest). Empty for a port without an outputs root."""

    root = getattr(port, "root", None)
    if root is None:
        return {}
    try:
        listed = drawing_catalog(root)
    except Exception:  # noqa: BLE001 - an unreadable catalogue adds nothing; the port's own listing stands
        return {}
    return {str(drawing): {"number": item.number, "title": item.title} for drawing, item in listed.items()}


class _WithMissing:
    """``port`` with the drawings the catalogue lists but the port cannot open added to
    ``drawing_ids``, so the scale reader counts them among the unreadable possible peers."""

    def __init__(self, port: Any, missing: Sequence[str]) -> None:
        self._port = port
        self._missing = tuple(missing)

    def drawing_ids(self) -> tuple[str, ...]:
        return (*(str(item) for item in self._port.drawing_ids()), *self._missing)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._port, name)


def _unit_port(port: Any, survey: _Survey) -> Any:
    return _WithMissing(port, survey.missing) if survey.missing else port


def _unreadable_peers(*units: Any) -> tuple[str, ...]:
    """Sheets the scale reader could not read while looking for a peer to borrow a unit factor
    from (``peer_sheet_unreadable:<id>`` notes): a full reading might borrow from any of them."""

    found = {
        str(note).removeprefix(_PEER_NOTE)
        for unit in units if unit is not None
        for note in getattr(unit, "notes", None) or ()
        if str(note).startswith(_PEER_NOTE)
    }
    return tuple(sorted(found))


def _survey(port: Any) -> _Survey:
    ids = tuple(str(item) for item in port.drawing_ids())
    listed = _catalogue(port)
    known = {drawing.upper() for drawing in ids}
    missing = tuple(drawing for drawing in listed if drawing.upper() not in known)
    info: dict[str, dict[str, str]] = {}
    revisions: dict[str, str] = {}
    views: dict[str, tuple[Any, ...]] = {}
    sheets: dict[str, Any] = {}
    unreadable: dict[str, str] = {}
    view_ids: dict[str, dict[str, str]] = {}
    for drawing in ids:
        raw = port.drawing_info(drawing) or {}
        info[drawing] = {"number": str(raw.get("number") or ""), "title": str(raw.get("title") or "")}
        try:
            sheet = load_sheet(port, drawing)
        except SheetNotFound as exc:
            unreadable[drawing] = type(exc).__name__
            continue
        sheets[drawing] = sheet
        views[drawing] = tuple(split_subviews(sheet))
        view_ids[drawing] = _view_ids(sheet, views[drawing])
        revisions[drawing] = str(sheet.source_revision or "")
        info[drawing] = {
            "number": info[drawing]["number"] or sheet.formal_number or "",
            "title": info[drawing]["title"] or sheet.title or "",
        }
    for drawing in missing:
        info[drawing] = dict(listed[drawing])
        unreadable[drawing] = "entities_missing"
    if missing:
        ids = tuple(sorted((*ids, *missing), key=lambda drawing: (info[drawing]["number"] or "~", drawing)))
    return _Survey(ids, info, revisions, views, sheets, unreadable, view_ids, missing)


def _view_ids(sheet: Any, views: Sequence[Any]) -> dict[str, str]:
    """Reader view key → the key used in fact keys and values.

    A titled view keeps the reader's key (its title, or ``primary``). The reader keys a view
    without a title, or one whose title another view of the sheet shares, by its
    reading-order position (``untitled#2``); such a view is keyed by its geometric anchor
    instead: the centre of its box measured from the frame's lower-left corner in paper
    millimetres, rounded to 10 mm (``untitled@410,280``). Two such views in one 10 mm cell
    add their smallest entity handle.
    """

    bases = [_ORDINAL_VIEW_KEY.sub("", view.key) for view in views]
    shared = {base for base in bases if bases.count(base) > 1}
    found: dict[str, str] = {}
    for view, base in zip(views, bases):
        if view.key == "primary" or (view.title is not None and base not in shared):
            found[view.key] = view.key
        else:
            found[view.key] = f"{base}@{_view_anchor(sheet, view)}"
    taken = [key for key in found.values()]
    for view in views:
        key = found[view.key]
        if key != view.key and taken.count(key) > 1:
            handles = sorted((entity.handle for entity in view.entities), key=_hex_order)
            found[view.key] = f"{key}:{handles[0]}" if handles else key
    return found


def _view_anchor(sheet: Any, view: Any) -> str:
    frame = sheet.frame_bbox
    scale = float(sheet.paper_scale or 1.0) or 1.0
    x0, y0, x1, y1 = view.bbox
    origin_x, origin_y = (frame[0], frame[1]) if frame else (0.0, 0.0)
    x = ((x0 + x1) / 2 - origin_x) / scale
    y = ((y0 + y1) / 2 - origin_y) / scale
    return f"{int(round(x / 10.0)) * 10},{int(round(y / 10.0)) * 10}"


def _unit_brief(unit: Any) -> dict[str, Any] | None:
    """The view's unit factor as a member fact carries it: no dimension checks, so an edited
    dimension elsewhere on the sheet does not change the member (the checks are in coverage)."""

    if unit is None:
        return None
    fact = unit.as_fact()
    peer = fact.get("peer")
    return {
        "status": fact.get("status"),
        "mm_per_unit": _round(fact.get("mm_per_unit"), 6),
        "basis": list(fact.get("basis") or ()),
        "scale_text": fact.get("scale_text"),
        "scale_text_handle": fact.get("scale_text_handle"),
        "peer": None if not peer else {
            name: peer.get(name) for name in ("drawing_id", "formal_number", "view_key", "scale_text_handle")
        },
        "reasons": list(fact.get("reasons") or ()),
    }


def _unit_full(unit: Any) -> dict[str, Any] | None:
    if unit is None:
        return None
    fact = dict(unit.as_fact())
    fact["mm_per_unit"] = _round(fact.get("mm_per_unit"), 6)
    fact["dimension_mode"] = _round(fact.get("dimension_mode"), 6)
    return fact


# --------------------------------------------------------------------------- column facts


def _outline_value(outline: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "kind": outline.kind,
        "source": outline.source,
        "handles": list(outline.handles),
        "anchor": outline.anchor,
        "layer": outline.layer,
        "bbox": _box(outline.bbox),
    }
    if outline.kind == "polygon":
        value["points"] = [_point(point) for point in outline.points]
    if outline.radius is not None:
        value["radius"] = _round(outline.radius)
    return value


def _mark_value(mark: Any) -> dict[str, Any]:
    return {
        "value": mark.raw,
        "mark_key": mark.key,
        "family": mark.family,
        "state": mark.state,
        "handles": list(mark.handles),
        "leader_handles": list(mark.leader_handles),
        "candidates": [
            {"value": item.raw, "mark_key": item.key, "handle": item.handle, "via": item.via}
            for item in mark.candidates
        ],
        "reasons": list(mark.reasons),
        "provenance": "deterministic",
    }


def _section_value(section: Any) -> dict[str, Any]:
    return {
        "status": section.status,
        "b": _round(section.b_mm, 1),
        "h": _round(section.h_mm, 1),
        "diameter": _round(section.diameter_mm, 1),
        "basis": list(section.basis),
        "reasons": list(section.reasons),
        "detail_ratio": _round(section.detail_ratio, 4),
    }


def _grid_value(grid: Any) -> dict[str, Any] | None:
    if grid.status == "no_axes":
        return None
    return {
        "status": grid.status,
        "label": grid.label,
        "x_axis": grid.x_axis.label if grid.x_axis else None,
        "y_axis": grid.y_axis.label if grid.y_axis else None,
        "offset_mm": _pair(grid.offset_mm),
        "offset_units": _pair(grid.offset_units, 3),
        "handles": list(grid.handles),
        "reasons": list(grid.reasons),
    }


def _spec_value(spec: Any, *names: str) -> dict[str, Any]:
    value = {"raw": spec.raw, "state": spec.state, "handle": spec.handle}
    for name in names:
        value[name] = getattr(spec, name)
    return value


def _inline_value(inline: Any) -> dict[str, Any] | None:
    if inline is None:
        return None
    return {
        "section": _spec_value(inline.section, "b_mm", "h_mm"),
        "longitudinal": _spec_value(inline.longitudinal, "count", "grade_token", "diameter_mm"),
        "stirrup": _spec_value(inline.stirrup, "grade_token", "diameter_mm", "spacing_dense_mm", "spacing_mm", "legs"),
        "side_bars": [{"raw": bar.raw, "handle": bar.handle, "position": bar.position} for bar in inline.side_bars],
        "handles": list(inline.handles),
    }


def _column_note_value(note: Any) -> dict[str, Any]:
    return {
        "text": note.text,
        "raw": note.raw,
        "handles": list(note.handles),
        "leader_handles": list(note.leader_handles),
        "basis": note.basis,
        "targets": note.targets,
    }


def _schedule_block(binding: Any, row_keys: Mapping[int, str]) -> dict[str, Any]:
    if binding is None:
        return {"agreement": "not_compared", "source": "none", "row_keys": [], "rows": [], "excluded_rows": [],
                "alias_conflicts": [], "reasons": ["not_bound"], "confidence_class": "low"}
    rows = []
    for link in binding.rows:
        row = link.row
        rows.append({
            "row_key": row_keys.get(id(row)),
            "style": row.style,
            "drawing_id": row.drawing_id,
            "detail_handle": row.detail_handle,
            "mark": row.mark,
            "elevation_range": row.elevation.raw if row.elevation else None,
            "section": row.section.raw,
            "relation": link.relation.relation,
            "relation_basis": list(link.relation.basis),
            "decided_by": list(link.relation.decided_by),
            "relation_evidence": list(link.relation.evidence),
            "section_match": link.section_match,
        })
    excluded = [
        {
            "row_key": row_keys.get(id(link.row)),
            "drawing_id": link.row.drawing_id,
            "elevation_range": link.row.elevation.raw if link.row.elevation else None,
            "relation_basis": list(link.relation.basis),
            "decided_by": list(link.relation.decided_by),
        }
        for link in binding.excluded
    ]
    return {
        "agreement": binding.section_agreement,
        "source": binding.source,
        "row_keys": [row["row_key"] for row in rows if row["row_key"]],
        "rows": rows,
        "excluded_rows": excluded,
        "alias_conflicts": [
            {
                "plan_mark": alias.plan_mark,
                "schedule_mark": alias.schedule_mark,
                "header_mark": alias.header_mark,
                "detail_handle": alias.detail_handle,
                "drawing_id": alias.drawing_id,
                "section_match": alias.section_match,
                "row_handles": list(alias.row_handles),
            }
            for alias in binding.alias_conflicts
        ],
        "reasons": list(binding.reasons),
        "confidence_class": binding.confidence_class,
    }


def _instance_value(instance: Any, binding: Any, row_keys: Mapping[int, str], survey: _Survey) -> dict[str, Any]:
    schedule = _schedule_block(binding, row_keys)
    return {
        "drawing_id": instance.drawing_id,
        "formal_number": instance.formal_number,
        "view_key": survey.view_id(instance.drawing_id, instance.view_key),
        "view_title": instance.view_title,
        "mark": _mark_value(instance.mark),
        "outline": _outline_value(instance.outline),
        "center": _point(instance.center),
        "section_mm": _section_value(instance.section),
        "unit_factor": _unit_brief(instance.unit),
        "grid": _grid_value(instance.grid),
        "elevation_range": level_range_dict(instance.elevation_range, instance.view_title_handles),
        "schedule": schedule,
        "inline_annotation": _inline_value(instance.inline),
        "notes": [_column_note_value(note) for note in instance.notes],
        "flags": list(instance.flags),
        "handles": list(instance.handles),
        "confidence_class": schedule["confidence_class"],
        "source": {**instance.source, "bbox": _box(instance.outline.bbox), "display_bbox": _box(instance.outline.bbox)},
    }


def _union(boxes: Iterable[Any]) -> list[float] | None:
    found = [box for box in boxes if box is not None]
    if not found:
        return None
    return _box((min(b[0] for b in found), min(b[1] for b in found), max(b[2] for b in found), max(b[3] for b in found)))


def _entity_box(sheet: Any, handle: str | None) -> Any:
    """The box of the one entity with this handle, a text's with its aligned extent (``text.box``);
    None when absent or drawn in several block occurrences."""

    if sheet is None or not handle:
        return None
    found = sheet.find(handle)
    if len(found) != 1:
        return None
    text = getattr(found[0], "text", None)
    return _union([found[0].bbox, getattr(text, "box", None)])


def _row_value(row: Any, survey: _Survey) -> dict[str, Any]:
    """The reader's ``ScheduleRow.as_dict()`` plus this tool's identity and evidence fields.

    ``source.display_bbox`` is the detail outline together with the row's own texts (mark,
    section, longitudinal, stirrup and side bars; not the shared header or level band).
    """

    value = row.as_dict()
    handle = row.detail_handle or row.mark_handle
    cell = dict(value.get("cell") or {})
    for name in ("cell_box", "range_box"):
        if cell.get(name) is not None:
            cell[name] = _box(cell[name])
    sheet = survey.sheets.get(row.drawing_id)
    texts = (row.mark_handle, row.section.handle, row.longitudinal.handle, row.stirrup.handle,
             *(bar.handle for bar in row.side_bars))
    detail = row.detail.bbox if row.detail is not None else None
    source = {**(value.get("source") or {}), "bbox": _box(detail)}
    source["display_bbox"] = _union([detail, *(_entity_box(sheet, text) for text in texts)])
    value.update({
        "kind": "column_schedule_row",
        "drawing_id": row.drawing_id,
        "formal_number": row.formal_number,
        "view_key": survey.view_id(row.drawing_id, row.view_key),
        "cell": cell,
        "evidence_refs": [f"cad-entity:{row.drawing_id}:{item}" for item in row.handles],
        "cad_entity": f"cad-entity:{row.drawing_id}:{handle}" if handle else None,
        "copied_to_plan": False,
        "source": source,
    })
    return value


def _segment_key(level: Mapping[str, Any] | None) -> tuple[str, str]:
    """A level segment's identity: each end's number, or its name key when it has none."""

    def end(item: Mapping[str, Any] | None) -> str:
        if not item:
            return ""
        if item.get("value_m") is not None:
            return f"{float(item['value_m']):.3f}"
        return "name:" + level_name_key(item.get("name"))

    return (end((level or {}).get("lower")), end((level or {}).get("upper")))


@dataclass
class _ColumnBuild:
    project_ref: str
    facts: list[_Fact]
    instances: list[_Fact]
    rows: list[_Fact]
    coverage: dict[str, _Fact]
    types: list[dict[str, Any]]
    conflicts: list[dict[str, Any]]
    level_scopes: dict[str, dict[str, dict[str, Any]]]
    drawings: dict[str, dict[str, str]]
    order: dict[str, int]
    column_sheets: tuple[str, ...]
    plan_sheets: tuple[str, ...]
    schedule_sheets: tuple[str, ...]
    unreadable: dict[str, str]
    revisions: dict[str, str] = field(default_factory=dict)
    run_keys: dict[str, str] = field(default_factory=dict)
    view_types: dict[str, tuple[str, ...]] = field(default_factory=dict)
    cross: _CrossSheet = field(default_factory=_CrossSheet)
    same_mark: dict[str, dict[str, Any]] = field(default_factory=dict)
    by_key: dict[str, _Fact] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.by_key = {fact.key: fact for fact in self.facts}

    def scope(self, drawing: str | None) -> dict[str, dict[str, Any]]:
        """The names the reader found numbered on ``drawing`` (its level scope)."""

        return self.level_scopes.get(drawing or "", {})

    def scope_of(self, drawings: Iterable[str]) -> dict[str, dict[str, Any]]:
        """The level scopes of several drawings; a name they number differently is left out."""

        merged: dict[str, dict[str, Any]] = {}
        dropped: set[str] = set()
        for drawing in drawings:
            for key, level in self.scope(drawing).items():
                known = merged.get(key)
                if key in dropped or (known is not None and abs(known["value_m"] - level["value_m"]) > ELEVATION_TOLERANCE_M):
                    merged.pop(key, None)
                    dropped.add(key)
                elif known is None:
                    merged[key] = level
        return merged


def _source_revision(drawing: str, survey: _Survey) -> dict[str, Any]:
    return {"sheet": survey.revisions.get(drawing, ""), "reader_version": READER_VERSION}


def _view_types(survey: _Survey) -> dict[str, tuple[str, ...]]:
    return {
        drawing: tuple(sorted({str(view.view_type) for view in views if view.view_type}))
        for drawing, views in survey.views.items()
    }


def _column_coverage_value(
    drawing: str,
    survey: _Survey,
    plans: Sequence[Any],
    schedules: Sequence[Any],
    bindings: Sequence[Any],
    scope: Mapping[str, Any],
    depends_on: Iterable[str],
) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for reading in plans:
        for key, value in reading.counts.items():
            counts[key] = counts.get(key, 0) + int(value)
    counts["open_line_groups"] = sum(len(reading.open_line_groups) for reading in plans)
    rows = [row for reading in schedules for row in reading.rows]
    row_counts = schedule_counts(rows) if rows else {}
    agreement: dict[str, int] = {}
    for binding in bindings:
        agreement[binding.section_agreement] = agreement.get(binding.section_agreement, 0) + 1
    unresolved = sum(
        1 for binding in bindings
        if _unresolved_names(level_range_dict(binding.instance.elevation_range), scope)
    ) + sum(1 for row in rows if _unresolved_names(level_range_dict(row.elevation), scope))
    unassigned = [ref.handle for reading in schedules for ref in reading.unassigned_marks]
    uncovered = [
        f"{name}:{counts[name]}"
        for name in ("ambiguous", "unlabeled", "base_outlines", "rejected_outlines", "stray_marks",
                     "wall_column_marks", "notes_unbound", "open_line_groups")
        if counts.get(name)
    ]
    if unassigned:
        uncovered.append(f"unassigned_schedule_marks:{len(unassigned)}")
    out_of_scope = [mark for reading in schedules for mark in reading.out_of_scope]
    if out_of_scope:
        uncovered.append(f"wall_column_schedule_cells:{len(out_of_scope)}")
    not_parsed = sum(1 for row in rows if row.state != "parsed")
    if not_parsed:
        uncovered.append(f"schedule_rows_not_parsed:{not_parsed}")
    disagreeing = sum(value for key, value in agreement.items() if key != "agree")
    if disagreeing:
        uncovered.append(f"instances_not_agreeing:{disagreeing}")
    if unresolved:
        uncovered.append(f"named_level_unresolved:{unresolved}")
    if not counts.get("outlines") and not rows:
        status = "no_column_marks"
    else:
        status = "partial" if uncovered else "complete"
    return {
        "drawing_id": drawing,
        "formal_number": survey.number(drawing),
        "drawing_title": survey.title(drawing),
        "status": status,
        "counts": {
            **{key: value for key, value in sorted(counts.items())},
            "schedule_rows": len(rows),
            "schedule_rows_parsed": sum(1 for row in rows if row.state == "parsed"),
            "named_level_unresolved": unresolved,
            "excluded_rows": sum(len(binding.excluded) for binding in bindings),
        },
        "agreement": dict(sorted(agreement.items())),
        "schedule_counts": dict(row_counts),
        "views": [
            {
                "view_key": survey.view_id(drawing, reading.view_key),
                "view_type": reading.view_type,
                "title": reading.view_title,
                "status": reading.status,
                "counts": {key: value for key, value in reading.counts.items() if value},
                "unit_factor": _unit_full(reading.unit),
            }
            for reading in plans
        ],
        "schedules": [
            {
                "view_key": survey.view_id(drawing, reading.view_key),
                "title": reading.view_title,
                "status": reading.status,
                "rows": len(reading.rows),
                "detail_unit": _unit_brief(reading.detail_unit),
                "unassigned_marks": [ref.handle for ref in reading.unassigned_marks],
                "out_of_scope": list(reading.out_of_scope),
            }
            for reading in schedules
        ],
        "uncovered": uncovered,
        "depends_on": sorted(set(depends_on) - {drawing}),
        "source_revision": _source_revision(drawing, survey),
        "source": {"drawing_number": drawing, "formal_number": survey.number(drawing), "drawing_title": survey.title(drawing)},
    }


def _build_columns(port: Any, project_ref: str) -> _ColumnBuild:
    survey = _survey(port)
    column_ids = tuple(
        drawing for drawing in survey.ids
        if any(view.view_type in _COLUMN_VIEW_TYPES for view in survey.views.get(drawing, ()))
    )
    plans: dict[str, list[Any]] = {}
    schedules: dict[str, list[Any]] = {}
    unit_port = _unit_port(port, survey)
    for drawing in column_ids:
        views = survey.views[drawing]
        plans[drawing] = [read_column_plan(view, port=unit_port) for view in views if view.kind in ("plan", "untitled")]
        schedules[drawing] = [read_column_schedule(view) for view in views if view.view_type == "column_schedule"]
    instances = [item for drawing in column_ids for reading in plans[drawing] for item in reading.instances]
    table_rows = [row for drawing in column_ids for reading in schedules[drawing] for row in reading.rows]
    in_place = {drawing: [row for reading in plans[drawing] for row in inline_rows(reading)] for drawing in column_ids}
    crossed = cross_bind(instances, [*table_rows, *(row for rows in in_place.values() for row in rows)])
    level_scopes = {str(drawing): _scope_levels(str(drawing), levels) for drawing, levels in crossed.level_scopes.items()}
    binding_of = {id(binding.instance): binding for binding in crossed.bindings}

    buildings: dict[str, list[Any]] = {}
    for item in instances:
        buildings.setdefault(item.drawing_id if in_place.get(item.drawing_id) else "main", []).append(item)
    run_of: dict[int, str] = {}
    for building, members in buildings.items():
        runs, _ = group_column_runs(members, building=building)
        for run in runs:
            for member in run.members:
                run_of[id(member)] = run.run_key

    parts = [(row.drawing_id or "", row.mark or "", row.elevation.raw if row.elevation else "") for row in table_rows]
    repeated = {item for item in parts if parts.count(item) > 1}
    row_keys: dict[int, str] = {}
    row_facts: list[_Fact] = []
    # A gap's subject ref (kind, drawing, the reader's view key, its key) → member fact keys.
    members: dict[tuple[str, str, str, str], list[str]] = {}
    for row, key_parts in zip(table_rows, parts):
        extra = (row.detail_handle or row.mark_handle or "",) if key_parts in repeated else ()
        key = stable_id("ground.schedule-row", project_ref, *key_parts, *extra)
        row_keys[id(row)] = key
        row_facts.append(_Fact(SCHEDULE_ROW_KIND, key, row.drawing_id, _row_value(row, survey)))
        anchor = row.detail_handle or row.mark_handle or ""
        members.setdefault(("column_schedule_row", row.drawing_id or "", row.view_key or "", anchor), []).append(key)

    instance_facts: list[_Fact] = []
    run_keys: dict[str, str] = {}
    seen: set[str] = set()
    for item in instances:
        binding = binding_of.get(id(item))
        key = stable_id("ground.column-instance", project_ref, item.drawing_id, item.anchor)
        if key in seen:
            key = stable_id(
                "ground.column-instance", project_ref, item.drawing_id, item.anchor,
                survey.view_id(item.drawing_id, item.view_key),
            )
        seen.add(key)
        members.setdefault(("column_instance", item.drawing_id or "", item.view_key or "", item.anchor), []).append(key)
        value = _instance_value(item, binding, row_keys, survey)
        if id(item) in run_of:
            run_keys[key] = run_of[id(item)]
        instance_facts.append(_Fact(
            COLUMN_INSTANCE_KIND, key, item.drawing_id, value, input_keys=tuple(value["schedule"]["row_keys"]),
            peers=_unreadable_peers(item.unit),
        ))

    coverage: dict[str, _Fact] = {}
    for drawing in column_ids:
        own = [binding for binding in crossed.bindings if binding.instance.drawing_id == drawing]
        depends = {
            sheet for fact in instance_facts if fact.drawing_id == drawing
            for sheet in _fact_drawings(fact.kind, fact.value, drawing)
        }
        coverage[drawing] = _Fact(
            COLUMN_COVERAGE_KIND,
            stable_id("ground.column-extraction-coverage", project_ref, drawing),
            drawing,
            _column_coverage_value(
                drawing, survey, plans[drawing], schedules[drawing], own, level_scopes.get(drawing, {}), depends,
            ),
            _revision_hash({drawing: survey.revisions.get(drawing, "")}),
            frame=None,
            peers=_unreadable_peers(*(reading.unit for reading in plans[drawing])),
        )

    types = _column_types(table_rows, in_place, crossed.bindings, row_keys, instance_facts, instances)
    conflicts = _alias_conflicts(crossed, table_rows, row_keys, survey)
    order = {drawing: index for index, drawing in enumerate(survey.ids)}
    same_mark = column_definitions(
        _definition_rows(table_rows, in_place, crossed.bindings, row_keys, instance_facts, instances), order,
    )
    cross = _cross_sheet(
        port, survey, project_ref,
        lambda: column_gaps(
            [reading for drawing in column_ids for reading in plans[drawing]],
            [reading for drawing in column_ids for reading in schedules[drawing]],
            crossed,
        ),
        lambda gap: [
            key for ref in gap.subject.refs
            for key in members.get((ref.kind, ref.drawing_id or "", ref.view_key or "", ref.key), ())
        ],
    )
    return _ColumnBuild(
        project_ref=project_ref,
        facts=[*row_facts, *instance_facts, *coverage.values(), *cross.facts],
        instances=instance_facts,
        rows=row_facts,
        coverage=coverage,
        types=types,
        conflicts=conflicts,
        level_scopes=level_scopes,
        drawings=survey.info,
        order=order,
        column_sheets=column_ids,
        plan_sheets=tuple(drawing for drawing in column_ids if any(r.instances for r in plans[drawing])),
        schedule_sheets=tuple(drawing for drawing in column_ids if any(r.rows for r in schedules[drawing])),
        unreadable=dict(survey.unreadable),
        revisions=dict(survey.revisions),
        run_keys=run_keys,
        view_types=_view_types(survey),
        cross=cross,
        same_mark=same_mark,
    )


def _fact_drawings(kind: str, value: Any, drawing: str) -> set[str]:
    """The drawings a fact was read from: its own, the unit's peer view, and those its value cites
    (schedule rows linked, excluded or in alias conflict; marked-slab occurrences and the
    sheets that corroborate or contradict its values; a coverage fact's ``depends_on``; a
    cross-sheet value's subject and statements)."""

    found = {drawing} if drawing else set()
    if not isinstance(value, Mapping):
        return found

    def drawings(items: Any) -> set[str]:
        return {str(item["drawing_id"]) for item in items or () if isinstance(item, Mapping) and item.get("drawing_id")}

    unit = value.get("unit_factor")
    peer = unit.get("peer") if isinstance(unit, Mapping) else None
    if isinstance(peer, Mapping) and peer.get("drawing_id"):
        found.add(str(peer["drawing_id"]))
    if kind == COLUMN_INSTANCE_KIND:
        schedule = value.get("schedule") or {}
        for name in ("rows", "excluded_rows", "alias_conflicts"):
            found |= drawings(schedule.get(name))
    elif kind == SLAB_INSTANCE_KIND:
        found |= drawings(value.get("occurrences"))
        for name, _ in _MARKED_QUANTITIES:
            quantity = value.get(name) or {}
            found |= drawings(quantity.get("corroboration")) | drawings(quantity.get("conflicts"))
        found |= {str(item) for item in value.get("handles_by_drawing") or {}}
    elif kind in (COLUMN_COVERAGE_KIND, SLAB_COVERAGE_KIND):
        found |= {str(item) for item in value.get("depends_on") or ()}
    elif kind == CROSS_SHEET_VALUE_KIND:
        found |= drawings(value.get("statements")) | drawings(value.get("occurrences")) | drawings([value.get("subject")])
    return found


def _column_types(
    table_rows: Sequence[Any],
    in_place: Mapping[str, Sequence[Any]],
    bindings: Sequence[Any],
    row_keys: Mapping[int, str],
    instance_facts: Sequence[_Fact],
    instances: Sequence[Any],
) -> list[dict[str, Any]]:
    """Column types: schedule rows grouped by mark key and level segment (not stored, §3.3)."""

    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    group_of: dict[int, tuple[Any, ...]] = {}
    in_place_rows = [row for rows in in_place.values() for row in rows]
    for row in [*table_rows, *in_place_rows]:
        level = level_range_dict(row.elevation)
        table = row.style == "section_detail"
        key = (
            "table" if table else "in_place",
            "" if table else f"{row.drawing_id}|{row.view_key}",
            row.mark_key or row.mark or "",
            _segment_key(level),
        )
        group_of[id(row)] = key
        entry = groups.get(key)
        if entry is None:
            entry = groups[key] = {
                "mark": row.mark,
                "mark_key": row.mark_key,
                "source": "table" if table else "in_place",
                "elevation_range": level.get("raw") if level else None,
                "elevation": level,
                "drawings": [],
                "row_keys": [],
                "rows": [],
                "header_marks": [],
                "instance_keys": [],
            }
        if row.drawing_id not in entry["drawings"]:
            entry["drawings"].append(row.drawing_id)
        if id(row) in row_keys:
            entry["row_keys"].append(row_keys[id(row)])
        entry["rows"].append({
            "section_mm": list(row.section_mm) if row.section_mm else None,
            "section": row.section.raw,
            "longitudinal": row.longitudinal.raw,
            "stirrup": row.stirrup.raw,
            "detail_handle": row.detail_handle,
            "state": row.state,
        })
        if row.header_mark and row.header_mark_key != row.mark_key and row.header_mark not in entry["header_marks"]:
            entry["header_marks"].append(row.header_mark)
    key_of_instance = {id(item): fact.key for item, fact in zip(instances, instance_facts)}
    for binding in bindings:
        instance_key = key_of_instance.get(id(binding.instance))
        for link in binding.rows:
            group = groups.get(group_of.get(id(link.row)))
            if group is not None and instance_key and instance_key not in group["instance_keys"]:
                group["instance_keys"].append(instance_key)
    ordered = sorted(
        groups.values(),
        key=lambda entry: (
            entry["source"] != "table",
            _mark_order(entry["mark_key"]),
            _segment_order(entry["elevation"]),
            entry["drawings"],
        ),
    )
    return ordered


def _definition_rows(
    table_rows: Sequence[Any],
    in_place: Mapping[str, Sequence[Any]],
    bindings: Sequence[Any],
    row_keys: Mapping[int, str],
    instance_facts: Sequence[_Fact],
    instances: Sequence[Any],
) -> list[dict[str, Any]]:
    """Schedule and in-place rows as ``same_mark_definitions.column_definitions`` reads them; a
    row's ``plans`` are the drawings of the instances bound to it that agree with it."""

    key_of_instance = {id(item): fact.key for item, fact in zip(instances, instance_facts)}
    bound: dict[int, list[str]] = {}
    plans: dict[int, list[str]] = {}
    for binding in bindings:
        instance_key = key_of_instance.get(id(binding.instance))
        for link in binding.rows:
            if instance_key:
                bound.setdefault(id(link.row), []).append(instance_key)
            if binding.section_agreement == "agree":
                plans.setdefault(id(link.row), []).append(binding.instance.drawing_id)
    found = []
    for row in [*table_rows, *(row for rows in in_place.values() for row in rows)]:
        level = level_range_dict(row.elevation) or {}
        lower, upper = level.get("lower") or {}, level.get("upper") or {}
        table = row.style == "section_detail"
        found.append({
            "mark_key": row.mark_key,
            "mark": row.mark,
            "source": SOURCE_TABLE if table else SOURCE_IN_PLACE,
            "drawing_id": row.drawing_id,
            "segment": _segment_key(level),
            "lower_m": lower.get("value_m"),
            "upper_m": upper.get("value_m"),
            "lower_text": lower.get("raw") or lower.get("name"),
            "upper_text": upper.get("raw") or upper.get("name"),
            "section_mm": list(row.section_mm) if row.section_mm else None,
            "diameter_mm": row.section.diameter_mm if row.section.state == "found" else None,
            "elevation": level.get("raw"),
            "section": "x".join(_num(item) for item in row.section_mm) if row.section_mm else row.section.raw,
            "longitudinal": _bar_text(row.longitudinal.as_dict()),
            "stirrup": row.stirrup.raw,
            "ref_keys": [row_keys[id(row)]] if table and id(row) in row_keys else bound.get(id(row), []),
            "plans": plans.get(id(row), []) if table else [],
        })
    return found


def _segment_order(level: Mapping[str, Any] | None) -> float:
    for side in ("lower", "upper"):
        item = (level or {}).get(side) or {}
        if item.get("value_m") is not None:
            return float(item["value_m"]) - (0.0 if side == "lower" else 1e-6)
    return -1e9


def _alias_conflicts(
    crossed: Any,
    table_rows: Sequence[Any],
    row_keys: Mapping[int, str],
    survey: _Survey,
) -> list[dict[str, Any]]:
    """Mark alias conflicts with both sides kept: the plan mark and the schedule cell."""

    found = []
    for alias in crossed.alias_conflicts:
        row = next(
            (item for item in table_rows if item.drawing_id == alias.drawing_id and item.detail_handle == alias.detail_handle),
            None,
        )
        plan_drawings = sorted({
            binding.instance.drawing_id for binding in crossed.bindings
            if any(
                item.drawing_id == alias.drawing_id and item.detail_handle == alias.detail_handle
                and item.plan_mark_key == alias.plan_mark_key
                for item in binding.alias_conflicts
            )
        })
        found.append({
            "kind": "mark_alias_conflict",
            "plan": {
                "mark": alias.plan_mark,
                "mark_key": alias.plan_mark_key,
                "instances": list(alias.instance_anchors),
                "drawings": plan_drawings,
                "text_handles": list(alias.plan_text_handles),
            },
            "schedule": {
                "mark": alias.schedule_mark,
                "mark_key": alias.schedule_mark_key,
                "header_mark": alias.header_mark,
                "drawing_id": alias.drawing_id,
                "formal_number": survey.number(alias.drawing_id),
                "detail_handle": alias.detail_handle,
                "row_key": row_keys.get(id(row)) if row is not None else None,
                "row_handles": list(alias.row_handles),
            },
            "section_match": alias.section_match,
        })
    return found


# --------------------------------------------------------------------------- slab facts


def _slab_note_value(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    return {
        "value": _round(value.value, 4),
        "low": _round(value.low, 4),
        "high": _round(value.high, 4),
        "value_raw": value.value_raw,
        "raw": value.raw,
        "source_raw": value.source_raw,
        "handles": list(value.handles),
        "basis": value.basis,
        "rule": value.rule,
        "elevation_kind": value.elevation_kind,
        "kind_raw": value.kind_raw,
        "note_scope": value.note_scope,
        "item": value.item,
        "provenance": "deterministic",
    }


def _exception_value(item: Any) -> dict[str, Any]:
    axis = item.axis_range
    return {
        "quantity": item.quantity,
        "value": _round(item.value, 4),
        "low": _round(item.low, 4),
        "high": _round(item.high, 4),
        "value_raw": item.value_raw,
        "scope_kind": item.scope_kind,
        "scope_text": item.scope_text,
        "scope_texts": list(item.scope_texts),
        "subject": item.subject,
        "axis_range": None if axis is None else {
            "labels": list(axis.labels),
            "orientation": axis.orientation,
            "coords": _pair(axis.coords, 3),
            "handles": list(axis.handles),
            "reason": axis.reason,
        },
        "elevation_kind": item.elevation_kind,
        "kind_raw": item.kind_raw,
        "raw": item.raw,
        "source_raw": item.source_raw,
        "handles": list(item.handles),
        "binding": item.binding,
        "label_handles": list(item.label_handles),
        "applies": item.applies,
        "rule": item.rule,
        "note_scope": item.note_scope,
        "item": item.item,
        "provenance": item.provenance,
    }


def _clause_value(clause: Any) -> dict[str, Any]:
    return {
        "text": clause.text,
        "source_raw": clause.source_raw,
        "handles": list(clause.handles),
        "pieces": list(clause.pieces),
        "reason": clause.reason,
        "triggers": list(clause.triggers),
        "note_scope": clause.note_scope,
        "item": clause.item,
    }


def _field_value(reading: Any, survey: _Survey) -> dict[str, Any]:
    slab_field, faces, coverage = reading.field, reading.faces, reading.coverage
    title = slab_field.title
    panels = faces.status == "panels"
    return {
        "drawing_id": slab_field.drawing_id,
        "formal_number": slab_field.formal_number,
        "view_key": survey.view_id(slab_field.drawing_id, slab_field.view_key),
        "view_type": slab_field.view_type,
        "title": None if title is None else {
            "text": title.text,
            "raw": title.raw,
            "handles": list(title.handles),
            "bbox": _box(title.bbox),
            "level": level_range_dict(title.level),
        },
        "default_thickness_mm": _slab_note_value(slab_field.default_thickness),
        "default_top_elevation_m": _slab_note_value(slab_field.default_top_elevation),
        "exceptions": [_exception_value(item) for item in slab_field.exceptions],
        "unparsed_clauses": [_clause_value(item) for item in slab_field.unparsed_clauses],
        "statements": [
            {"kind": item.kind, "value": item.value, "raw": item.raw, "source_raw": item.source_raw,
             "handles": list(item.handles), "note_scope": item.note_scope, "item": item.item}
            for item in slab_field.statements
        ],
        "missing": [
            {"quantity": item.quantity, "reason": item.reason, "handles": list(item.handles)}
            for item in slab_field.missing
        ],
        "conflicts": [
            {"quantity": item.quantity, "values": [_slab_note_value(value) for value in item.values]}
            for item in slab_field.conflicts
        ],
        "title_agreement": slab_field.title_agreement,
        "status": slab_field.status,
        "confidence_class": slab_field.confidence_class,
        "panel_status": faces.status,
        "panel_reasons": list(faces.reasons),
        "panel_counts": dict(coverage.panel_counts) if panels else None,
        "panel_area_m2": dict(coverage.panel_area_m2) if panels else None,
        "unit_factor": _unit_brief(faces.unit),
        "items_read": slab_field.items_read,
        "shared_notes_read": slab_field.shared_notes_read,
        "note_handles": list(slab_field.note_handles),
        "handles": list(slab_field.handles),
        "source": {
            "drawing_number": slab_field.drawing_id,
            "formal_number": slab_field.formal_number,
            "drawing_title": survey.title(slab_field.drawing_id),
            "handle": slab_field.source_handle,
            "bbox": _box(slab_field.source_bbox),
        },
    }


def _panel_quantity(value: Any) -> dict[str, Any]:
    """A panel's thickness or top elevation; on an unresolved panel the withheld sheet value is
    ``candidate`` (also listed in ``candidates``), never ``value``."""

    candidate = getattr(value, "candidate", None)
    return {
        "value": _round(value.value, 4),
        "low": _round(value.low, 4),
        "high": _round(value.high, 4),
        "raw": value.raw,
        "handles": list(value.handles),
        "basis": value.basis,
        "provenance": value.provenance,
        "elevation_kind": value.elevation_kind,
        "pending_exceptions": [
            {"raw": item.raw, "reason": item.reason, "handles": list(item.handles), "note": item.note}
            for item in value.pending
        ],
        "candidates": [
            {"value": _round(number, 4), "basis": basis, "handles": list(handles)}
            for number, basis, handles in value.candidates
        ],
        "candidate": None if candidate is None else {
            "value": _round(candidate.value, 4), "low": _round(candidate.low, 4), "high": _round(candidate.high, 4),
            "raw": candidate.raw, "basis": candidate.basis, "handles": list(candidate.handles),
        },
        "flags": list(getattr(value, "flags", ()) or ()),
        "reason": value.reason,
    }


def _rebar_spec_text(raw: str) -> dict[str, Any]:
    """A rebar text as written (glyph codes kept), its grade letters (``C18@100``) and its grade."""

    code = next((int(found) for found in re.findall(r"%%(13\d)", raw or "")), None)
    return {"raw": raw, "text": grade_letters(raw), **grade_fields(code)}


def _rebar_item(item: Any) -> dict[str, Any]:
    return {
        **_rebar_spec_text(item.raw),
        "text_handle": item.text_handle,
        "bar_handle": item.bar_handle,
        "direction": item.direction,
        "basis": item.basis,
        "length_in_panel_mm": _round(item.length_in_panel_mm, 1),
    }


def _panel_rebar(rebar: Any) -> dict[str, Any] | None:
    """Bound texts without flags by family; flagged texts apart (never counted as bound)."""

    if rebar is None:
        return None
    return {
        "bottom": [_rebar_item(item) for item in rebar.bottom],
        "top": [_rebar_item(item) for item in rebar.top],
        "extensions": [_rebar_item(item) for item in rebar.extensions],
        "flagged": [
            {**_rebar_item(item), "flags": list(item.flags)} for item in getattr(rebar, "flagged", ()) or ()
        ],
        "ambiguous": [
            {"raw": item.raw, "text_handle": item.text_handle, "bar_handles": list(item.bar_handles),
             "reason": getattr(item, "reason", None)}
            for item in rebar.ambiguous
        ],
        "bars_without_text": list(rebar.bars_without_text),
    }


def _panel_value(panel: Any, reading: Any, survey: _Survey, rebar: Any) -> dict[str, Any]:
    """A panel; ``panel_key`` is the reader's key (axis bay + ordinal in the bay), kept opaque."""

    geometry, classification = panel.geometry, panel.classification
    texts = [
        {"kind": text.kind, "raw": text.raw, "value": text.value, "handle": text.handle,
         "bbox": _box(text.bbox), "number": _round(text.number, 4)}
        for text in panel.local_texts
    ]
    anchor = next(iter([text["handle"] for text in texts] + list(classification.cue_handles)), None)
    drawing = reading.field.drawing_id
    return {
        "drawing_id": drawing,
        "formal_number": reading.field.formal_number,
        "view_key": survey.view_id(drawing, panel.view_key),
        "panel_key": panel.key,
        "classification": {
            "value": classification.value,
            "cues": list(classification.cues),
            "void_reasons": list(classification.void_reasons),
            "reason": classification.reason,
            "evidence": [
                {"cue": item.cue, "handles": list(item.handles), "detail": item.detail}
                for item in classification.evidence
            ],
        },
        "geometry": {
            "bbox": _box(geometry.bbox),
            "outline": [_point(point) for point in geometry.outline],
            "holes": [[_point(point) for point in ring] for ring in geometry.holes],
            "is_rect": geometry.is_rect,
            "area_units": _round(geometry.area_units, 3),
            "area_m2": _round(geometry.area_m2, 3),
            "size_mm": _pair(geometry.size_mm),
            "equivalent_width_mm": _round(geometry.equivalent_width_mm, 1),
            "boundary_handles": list(geometry.boundary_handles),
            "basis": geometry.basis,
        },
        "grid_bay": None if panel.grid_bay is None else {"x": list(panel.grid_bay.x), "y": list(panel.grid_bay.y)},
        "grid_relative_mm": _pair(panel.grid_relative_mm),
        "thickness_mm": _panel_quantity(panel.thickness),
        "top_elevation_m": _panel_quantity(panel.top_elevation),
        "local_texts": texts,
        "rebar": _panel_rebar(rebar),
        "mark": panel.mark,
        "identity": panel.identity,
        "identity_basis": panel.identity_basis,
        "handles": list(panel.handles),
        "confidence_class": panel.confidence_class,
        "source": {
            "drawing_number": drawing,
            "formal_number": reading.field.formal_number,
            "drawing_title": survey.title(drawing),
            "handle": anchor,
            "bbox": _box(geometry.bbox),
            "display_bbox": _box(geometry.bbox),
        },
    }


def _statement(item: Any) -> dict[str, Any]:
    return {
        "drawing_id": item.drawing_id,
        "handles": list(item.handles),
        "raw": item.raw,
        "value": _round(item.value, 4),
        "basis": item.basis,
        "agrees": item.agrees,
        "source_raw": item.source_raw,
        "item": item.item,
    }


def _marked_value(value: Any) -> dict[str, Any]:
    return {
        "value": _round(value.value, 4),
        "raw": value.raw,
        "handles": list(value.handles),
        "drawing_id": value.drawing_id,
        "basis": value.basis,
        "status": value.status,
        "corroboration": [_statement(item) for item in value.corroboration],
        "conflicts": [_statement(item) for item in value.conflicts],
        "reason": value.reason,
        "provenance": "deterministic",
    }


def _extent(extent: Any) -> dict[str, Any] | None:
    if extent is None:
        return None
    return {
        "x": list(extent.x) if extent.x else None,
        "y": list(extent.y) if extent.y else None,
        "overhang_mm": {key: _round(value, 1) for key, value in (extent.overhang_mm or {}).items()} or None,
        "overhang_units": {key: _round(value, 3) for key, value in (extent.overhang_units or {}).items()} or None,
        "reason": extent.reason,
    }


def _occurrence(item: Any, survey: _Survey) -> dict[str, Any]:
    return {
        "drawing_id": item.drawing_id,
        "formal_number": item.formal_number,
        "view_key": survey.view_id(item.drawing_id, item.view_key),
        "outline_handles": list(item.outline_handles),
        "outline": [_point(point) for point in item.outline],
        "bbox": _box(item.bbox),
        "matched_by": item.matched_by,
        "grid": _extent(item.grid),
        "leader_handle": item.leader_handle,
        "mark_handle": item.mark_handle,
        "size_mm": _pair(item.size_mm),
    }


_MARKED_QUANTITIES = (
    ("thickness_mm", "thickness"),
    ("bottom_elevation_m", "bottom_elevation"),
    ("top_elevation_m", "top_elevation"),
    ("concrete", "concrete"),
    ("impermeability", "impermeability"),
)
_QUANTITY_LABELS = {
    "thickness_mm": "板厚",
    "bottom_elevation_m": "板底标高",
    "top_elevation_m": "板面标高",
    "concrete": "混凝土等级",
    "impermeability": "抗渗等级",
}


def _feature_value(item: Any) -> dict[str, Any]:
    return {
        "kind": item.kind,
        "name": item.name,
        "drawing_id": item.drawing_id,
        "handle": item.handle,
        "raw": item.raw,
        "dims_mm": list(item.dims_mm),
        "depth_mm": item.depth_mm,
        "spans": item.spans,
        "axis": item.axis,
        "axis_range": list(item.axis_range) if item.axis_range else None,
        "bay": {"x": list(item.bay[0]), "y": list(item.bay[1])},
        "offset_mm": {"x": item.offset_mm[0], "y": item.offset_mm[1]},
        "anchor": _point(item.anchor),
        "anchor_basis": item.anchor_basis,
        "leader_handles": list(item.leader_handles),
        "line_handles": list(item.line_handles),
    }


def _rebar_role_value(item: Any) -> dict[str, Any]:
    return {
        "drawing_id": item.drawing_id,
        "spec_handle": item.spec_handle,
        **_rebar_spec_text(item.spec),
        "label_handle": item.label_handle,
        "label": item.label,
        "face": item.face,
        "continuity": item.continuity,
        "direction": item.direction,
        "bar_handle": item.bar_handle,
        "ends": [{"axis": axis, "offset_mm": offset} for axis, offset in item.ends] if item.ends else None,
        "length_mm": item.length_mm,
    }


def _slab_instance_value(slab: Any, survey: _Survey) -> dict[str, Any]:
    """A marked slab; ``handles`` are those on its own drawing, ``handles_by_drawing`` every cited one."""

    own = next((item for item in slab.occurrences if item.drawing_id == slab.drawing_id), None)
    value: dict[str, Any] = {
        "mark": slab.mark,
        "mark_key": slab.mark_key,
        "slab_kind": slab.slab_kind,
        "mark_text": slab.mark_text,
        "mark_handle": slab.mark_handle,
        "drawing_id": slab.drawing_id,
        "formal_number": slab.formal_number,
        "view_key": survey.view_id(slab.drawing_id, slab.view_key),
        "outline_status": slab.outline_status,
    }
    for name, attribute in _MARKED_QUANTITIES:
        value[name] = _marked_value(getattr(slab, attribute))
    by_drawing = getattr(slab, "handles_by_drawing", None) or {slab.drawing_id: slab.handles}
    value.update({
        "occurrences": [_occurrence(item, survey) for item in slab.occurrences],
        "size_mm": _pair(slab.size_mm),
        "grid": _extent(slab.grid),
        "rebar_texts": [
            {"drawing_id": item.drawing_id, "handle": item.handle, **_rebar_spec_text(item.value)} for item in slab.rebar_texts
        ],
        "rebar_labels": [{"drawing_id": item.drawing_id, "handle": item.handle, "raw": item.raw} for item in slab.rebar_labels],
        "features": [_feature_value(item) for item in getattr(slab, "features", ())],
        "rebar_roles": [_rebar_role_value(item) for item in getattr(slab, "rebar_roles", ())],
        "conflicts": [
            {"quantity": name, "values": [_statement(item) for item in getattr(slab, attribute).conflicts]}
            for name, attribute in _MARKED_QUANTITIES
            if getattr(slab, attribute).status == "conflict"
        ],
        "unit_factor": _unit_brief(slab.unit),
        "handles": list(slab.handles),
        "handles_by_drawing": {str(drawing): list(handles) for drawing, handles in sorted(by_drawing.items())},
        "confidence_class": slab.confidence_class,
        "warnings": list(slab.warnings),
        "source": {
            "drawing_number": slab.drawing_id,
            "formal_number": slab.formal_number,
            "drawing_title": survey.title(slab.drawing_id),
            "handle": slab.source_handle,
            "bbox": _box(slab.source_bbox),
            "display_bbox": _box(own.bbox) if own is not None else None,
        },
    })
    return value


def _slab_coverage_value(
    reading: Any, survey: _Survey, occurring: Sequence[str], depends_on: Iterable[str],
) -> dict[str, Any]:
    coverage = reading.coverage
    drawing = coverage.drawing_id
    uncovered = list(coverage.uncovered)
    for view in coverage.views:
        if view.panel_counts.get("unresolved"):
            uncovered.append(f"unresolved_panels:{view.view_key}:{view.panel_counts['unresolved']}")
        if view.unparsed_clauses:
            uncovered.append(f"unparsed_clauses:{view.view_key}:{len(view.unparsed_clauses)}")
        if view.missing:
            uncovered.append(f"missing_defaults:{view.view_key}:{'+'.join(view.missing)}")
        if view.ambiguous_rebar:
            uncovered.append(f"ambiguous_rebar:{view.view_key}:{len(view.ambiguous_rebar)}")
        if view.unbound_rebar:
            uncovered.append(f"unbound_rebar:{view.view_key}:{len(view.unbound_rebar)}")
    if not coverage.views and not coverage.marked_slabs and not occurring:
        status = "no_slab_definition"
    else:
        status = "partial" if uncovered or not coverage.views else "complete"
    return {
        "drawing_id": coverage.drawing_id,
        "formal_number": coverage.formal_number,
        "drawing_title": coverage.title,
        "status": status,
        "views": [
            {
                "view_key": survey.view_id(drawing, view.view_key),
                "title": view.title,
                "status": view.status,
                "reasons": list(view.reasons),
                "panel_counts": dict(view.panel_counts),
                "panel_area_m2": dict(view.panel_area_m2),
                "default_thickness_mm": _round(view.default_thickness_mm, 1),
                "default_top_elevation_m": _pair(view.default_top_elevation_m, 4),
                "defaults_found": list(view.defaults_found),
                "missing": list(view.missing),
                "exceptions": dict(view.exceptions),
                "unparsed_clauses": len(view.unparsed_clauses),
                "panels_with_pending": view.panels_with_pending,
                "h_texts": dict(view.h_texts),
                "h_texts_unattached": list(view.h_texts_unattached),
                "rebar": dict(view.rebar),
                "ambiguous_rebar": list(view.ambiguous_rebar),
                "unbound_rebar": list(view.unbound_rebar),
                "nearest_baseline": dict(view.nearest_baseline),
                "uncovered": list(view.uncovered),
                "uncovered_handles": list(view.uncovered_handles),
                "warnings": list(view.warnings),
            }
            for view in coverage.views
        ],
        "marked_slabs": list(coverage.marked_slabs),
        "occurrences_of": list(occurring),
        "other_views": [
            {"view_key": survey.view_id(drawing, key), "kind": kind, "view_type": view_type, "title": title}
            for key, kind, view_type, title in coverage.other_views
        ],
        "totals": dict(coverage.totals),
        "uncovered": uncovered,
        "depends_on": sorted(set(depends_on) - {drawing}),
        "source_revision": _source_revision(drawing, survey),
        "source": {
            "drawing_number": coverage.drawing_id,
            "formal_number": coverage.formal_number,
            "drawing_title": coverage.title or survey.title(coverage.drawing_id),
        },
    }


@dataclass
class _SlabBuild:
    project_ref: str
    facts: list[_Fact]
    fields: list[_Fact]
    panels: list[_Fact]
    instances: list[_Fact]
    coverage: dict[str, _Fact]
    conflicts: list[dict[str, Any]]
    drawings: dict[str, dict[str, str]]
    order: dict[str, int]
    slab_sheets: tuple[str, ...]
    foundation_sheets: tuple[str, ...]
    unreadable: dict[str, str]
    revisions: dict[str, str] = field(default_factory=dict)
    warnings: dict[str, tuple[str, ...]] = field(default_factory=dict)
    view_types: dict[str, tuple[str, ...]] = field(default_factory=dict)
    cross: _CrossSheet = field(default_factory=_CrossSheet)
    same_mark: dict[str, dict[str, Any]] = field(default_factory=dict)
    by_key: dict[str, _Fact] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.by_key = {fact.key: fact for fact in self.facts}


def _panel_anchor(panel: Any) -> str:
    """A panel's geometric anchor: the centre of its box from the grid origin (10 mm), else in drawing units."""

    relative = panel.grid_relative_mm
    if relative is not None:
        x, y = (relative[0] + relative[2]) / 2, (relative[1] + relative[3]) / 2
        return f"c{int(round(x / 10.0)) * 10},{int(round(y / 10.0)) * 10}mm"
    x0, y0, x1, y1 = panel.geometry.bbox
    return f"c{_round((x0 + x1) / 2, 1):g},{_round((y0 + y1) / 2, 1):g}"


def _build_slabs(port: Any, project_ref: str) -> _SlabBuild:
    survey = _survey(port)

    def view_types(drawing: str) -> set[Any]:
        return {view.view_type for view in survey.views.get(drawing, ())}

    foundation = tuple(drawing for drawing in survey.ids if "foundation_plan" in view_types(drawing))
    slab_ids = tuple(drawing for drawing in survey.ids if "slab_plan" in view_types(drawing) or drawing in foundation)
    unit_port = _unit_port(port, survey)
    units = {
        (drawing, view.key): project_unit_factor(unit_port, view)
        for drawing in slab_ids for view in survey.views[drawing] if view.kind == "plan"
    }
    sheet_peers: dict[str, set[str]] = {}
    for (drawing, _), unit in units.items():
        sheet_peers.setdefault(drawing, set()).update(_unreadable_peers(unit))
    readings = {}
    for drawing in slab_ids:
        related = [survey.sheets[other] for other in foundation if other != drawing] if drawing in foundation else []
        readings[drawing] = read_slab_sheet(survey.sheets[drawing], units=units, related=related)

    field_facts: list[_Fact] = []
    panel_facts: list[_Fact] = []
    warnings: dict[str, list[str]] = {}
    # Gap subject refs (drawing, the reader's view key[, panel key]) → field / panel fact keys.
    field_of: dict[tuple[str, str], str] = {}
    panels_of: dict[tuple[str, str, str], list[str]] = {}
    for drawing in slab_ids:
        for reading in readings[drawing].views:
            view_key = survey.view_id(drawing, reading.field.view_key)
            field_key = stable_id("ground.slab-field", project_ref, drawing, view_key)
            field_of[(drawing, reading.field.view_key or "")] = field_key
            field_facts.append(_Fact(
                SLAB_FIELD_KIND, field_key, drawing, _field_value(reading, survey),
                peers=_unreadable_peers(reading.faces.unit),
            ))
            rebar = {item.panel_index: item for item in reading.rebar.panels}
            seen: dict[str, int] = {}
            for panel in reading.faces.panels:
                seen[panel.key] = seen.get(panel.key, 0) + 1
            for panel in reading.faces.panels:
                parts: tuple[str, ...] = (drawing, view_key, panel.key)
                if seen[panel.key] > 1:
                    parts = (*parts, _panel_anchor(panel))
                    warnings.setdefault(drawing, []).append(
                        f"panel_key_repeated：{survey.number(drawing)} 的「{view_key}」里区格键 {panel.key} 重复，"
                        "这些区格的身份改用区格中心的几何锚区分。"
                    )
                panel_facts.append(_Fact(
                    SLAB_PANEL_KIND, stable_id("ground.slab-panel", project_ref, *parts), drawing,
                    _panel_value(panel, reading, survey, rebar.get(panel.index)), input_keys=(field_key,),
                ))
                panels_of.setdefault((drawing, reading.field.view_key or "", panel.key), []).append(panel_facts[-1].key)

    instance_facts: list[_Fact] = []
    by_mark: dict[str, _Fact] = {}
    occurring: dict[str, list[str]] = {}
    own_readings: list[dict[str, Any]] = []
    for drawing in slab_ids:
        for slab in readings[drawing].marked:
            value = _slab_instance_value(slab, survey)
            own_readings.append({
                "mark_key": slab.mark_key,
                "mark": slab.mark,
                "drawing_id": slab.drawing_id,
                "values": {
                    name: value[name]["value"] if value[name]["status"] not in ("conflict", "missing") else None
                    for name, _ in _MARKED_QUANTITIES
                },
                "linked": [item["drawing_id"] for item in value["occurrences"]],
                "mark_handle": slab.mark_handle,
            })
            existing = by_mark.get(slab.mark_key)
            if existing is not None:
                also = existing.value.setdefault("also_marked_on", [])
                if slab.drawing_id not in also:
                    also.append(slab.drawing_id)
                known = {item["drawing_id"] for item in existing.value["occurrences"]}
                existing.value["occurrences"].extend(
                    item for item in value["occurrences"] if item["drawing_id"] not in known
                )
                merged = existing.value["handles_by_drawing"]
                for sheet, handles in value["handles_by_drawing"].items():
                    merged[sheet] = _handles(merged.get(sheet, ()), handles)
                continue
            fact = _Fact(SLAB_INSTANCE_KIND, stable_id("ground.slab-instance", project_ref, slab.mark_key),
                         slab.drawing_id, value)
            by_mark[slab.mark_key] = fact
            instance_facts.append(fact)
    for fact in instance_facts:
        fact.value["handles_by_drawing"] = dict(sorted(fact.value["handles_by_drawing"].items()))
        for item in fact.value["occurrences"]:
            if item["drawing_id"] != fact.drawing_id:
                occurring.setdefault(item["drawing_id"], []).append(fact.value["mark"])
        sheets = {fact.drawing_id, *(item["drawing_id"] for item in fact.value["occurrences"])}
        fact.peers = tuple(sorted(set().union(*(sheet_peers.get(sheet, set()) for sheet in sheets))))

    coverage: dict[str, _Fact] = {}
    for drawing in slab_ids:
        depends = set(foundation if drawing in foundation else ())
        for fact in instance_facts:
            if fact.drawing_id == drawing or any(item["drawing_id"] == drawing for item in fact.value["occurrences"]):
                depends |= _fact_drawings(fact.kind, fact.value, fact.drawing_id)
        coverage[drawing] = _Fact(
            SLAB_COVERAGE_KIND,
            stable_id("ground.slab-extraction-coverage", project_ref, drawing),
            drawing,
            _slab_coverage_value(readings[drawing], survey, occurring.get(drawing, ()), depends),
            _revision_hash({drawing: survey.revisions.get(drawing, "")}),
            frame=None,
            peers=tuple(sorted(sheet_peers.get(drawing, ()))),
        )
    order = {drawing: index for index, drawing in enumerate(survey.ids)}

    def slab_members(gap: Any) -> list[str]:
        """A marked slab's gap → its instance; a view's (field, panels, notes, unit) → its panels and field."""

        subject = gap.subject
        if subject.kind == "marked_slab":
            return [by_mark[ref.key].key for ref in subject.refs if ref.key in by_mark]
        panels = [
            key for ref in subject.refs if ref.kind == "slab_panel"
            for key in panels_of.get((ref.drawing_id, ref.view_key or "", ref.key), ())
        ]
        field_key = field_of.get((subject.drawing_id, subject.view_key or ""))
        return [*panels, *([field_key] if field_key else [])]

    cross = _cross_sheet(port, survey, project_ref, lambda: slab_gaps(readings[drawing] for drawing in slab_ids), slab_members)
    for item in own_readings:
        item["ref_key"] = by_mark[item["mark_key"]].key if item["mark_key"] in by_mark else None
    return _SlabBuild(
        project_ref=project_ref,
        facts=[*field_facts, *panel_facts, *instance_facts, *coverage.values(), *cross.facts],
        fields=field_facts,
        panels=panel_facts,
        instances=instance_facts,
        coverage=coverage,
        conflicts=_slab_conflicts(field_facts, panel_facts, instance_facts, survey),
        drawings=survey.info,
        order=order,
        slab_sheets=slab_ids,
        foundation_sheets=foundation,
        unreadable=dict(survey.unreadable),
        revisions=dict(survey.revisions),
        warnings={drawing: tuple(dict.fromkeys(texts)) for drawing, texts in warnings.items()},
        view_types=_view_types(survey),
        cross=cross,
        same_mark=slab_definitions(own_readings, order),
    )


def _slab_conflicts(
    fields: Sequence[_Fact], panels: Sequence[_Fact], instances: Sequence[_Fact], survey: _Survey,
) -> list[dict[str, Any]]:
    """Every disagreement the readers kept, both sides with their handles."""

    found: list[dict[str, Any]] = []
    for fact in instances:
        for conflict in fact.value["conflicts"]:
            found.append({
                "kind": "marked_slab_value_conflict",
                "subject_key": fact.key,
                "mark": fact.value["mark"],
                "quantity": conflict["quantity"],
                "drawings": sorted({item["drawing_id"] for item in conflict["values"] if item["drawing_id"]}),
                "values": [
                    _slim({"value": item["value"], "raw": item["raw"], "drawing": survey.number(item["drawing_id"]),
                           "handles": item["handles"], "basis": item["basis"]})
                    for item in conflict["values"]
                ],
            })
    for fact in fields:
        for conflict in fact.value["conflicts"]:
            found.append({
                "kind": "sheet_note_default_conflict",
                "subject_key": fact.key,
                "quantity": conflict["quantity"],
                "drawings": [fact.drawing_id],
                "values": [
                    _slim({"value": item["value"], "low": item["low"], "high": item["high"], "raw": item["raw"],
                           "drawing": survey.number(fact.drawing_id), "handles": item["handles"]})
                    for item in conflict["values"]
                ],
            })
    for fact in panels:
        for name in ("thickness_mm", "top_elevation_m"):
            quantity = fact.value[name]
            if quantity["basis"] == "conflict":
                found.append({
                    "kind": "panel_value_conflict",
                    "subject_key": fact.key,
                    "quantity": name,
                    "drawings": [fact.drawing_id],
                    "values": [
                        _slim({"value": item["value"], "basis": item["basis"], "drawing": survey.number(fact.drawing_id),
                               "handles": item["handles"]})
                        for item in quantity["candidates"]
                    ],
                })
    return found


# --------------------------------------------------------------------------- memo and Ground writes


class _Memo:
    """The last builds of one tool, keyed by every input sheet's cache token."""

    def __init__(self, size: int = 2) -> None:
        self._items: OrderedDict[Hashable, Any] = OrderedDict()
        self._size = size
        self._lock = threading.Lock()

    def get(self, key: Hashable) -> Any | None:
        with self._lock:
            found = self._items.get(key)
            if found is not None:
                self._items.move_to_end(key)
            return found

    def put(self, key: Hashable, value: Any) -> None:
        with self._lock:
            self._items[key] = value
            self._items.move_to_end(key)
            while len(self._items) > self._size:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


_COLUMN_MEMO = _Memo()
_SLAB_MEMO = _Memo()
_BUILD_LOCK = threading.Lock()
_WRITE_LOCK = threading.Lock()


def clear_column_slab_memo() -> None:
    """Forget the memoised readings (the next call re-reads every sheet)."""

    _COLUMN_MEMO.clear()
    _SLAB_MEMO.clear()


def _port_state(port: Any) -> Hashable | None:
    """Every sheet's cache token plus what else ``load_sheet`` keys on; None when uncacheable."""

    cache_token = getattr(port, "cache_token", None)
    if not callable(cache_token):
        return None
    tokens = []
    for drawing in port.drawing_ids():
        token = cache_token(drawing)
        if token is None:
            return None
        tokens.append((str(drawing), token))
    roles, _ = layer_role_source()
    listed = tuple(sorted((drawing, item["number"], item["title"]) for drawing, item in _catalogue(port).items()))
    state = (READER_VERSION, tuple(sorted(roles.items())), tuple(tokens), listed)
    try:
        hash(state)
    except TypeError:
        return None
    return state


def _built(memo: _Memo, builder: Callable[[Any, str], Any], port: Any, project_ref: str) -> Any:
    state = _port_state(port)
    key = None if state is None else (project_ref, state)
    if key is not None and (found := memo.get(key)) is not None:
        return found
    with _BUILD_LOCK:
        if key is not None and (found := memo.get(key)) is not None:
            return found
        build = builder(port, project_ref)
        if key is not None:
            memo.put(key, build)
    return build


@dataclass
class _Written:
    """The outcome of one call's Ground write.

    ``held``: facts of the reading that may depend on an unreadable sheet; nothing was written
    for them and they stand at their current Ground revision (the ``_Fact`` carries that
    revision's value, ``stale`` the unreadable sheets). ``kept``: this tool's Ground facts the
    reading did not yield that are not retracted (see ``_write``). ``unwritten``: facts that
    may depend on an unreadable sheet and have no live Ground revision (not written, not
    shown, only counted). ``unreadable`` includes ``lost``: drawings whose entities file is
    missing while the catalogue or the sheet index still knows them (``_entities_missing``).
    ``sources``: unreadable sheets any column instance or marked slab may have been read from,
    with the basis (``_possible_sources``); ``peers``: unreadable sheets a fact of the reading
    names as a possible unit-factor peer. ``retracted_from``: drawing → its formal number and
    how many facts on it were retracted. ``cross_paused``: why no cross-sheet value was written
    or retracted (``_CrossSheet.paused``, or ``unreadable`` when a sheet is lost).
    """

    refs: dict[str, str]
    written: int
    reused: int
    retracted: int
    retired: frozenset[str]
    held: dict[str, _Fact] = field(default_factory=dict)
    kept: list[_Fact] = field(default_factory=list)
    unwritten: list[_Fact] = field(default_factory=list)
    unreadable: dict[str, str] = field(default_factory=dict)
    lost: dict[str, dict[str, str]] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)
    peers: frozenset[str] = frozenset()
    retracted_from: dict[str, tuple[str, int]] = field(default_factory=dict)
    cross_paused: str = ""
    outcome: dict[str, bool] = field(default_factory=dict)

    def scoped(self, build: Any, drawings: Collection[str]) -> "_Written":
        """The counts and warnings of a call on ``drawings``: the facts ``_scoped_keys`` names and
        the retractions on those drawings; ``refs`` stays whole (cards cite rows elsewhere)."""

        keys = _scoped_keys(build, drawings)
        wanted = set(drawings)

        def ours(fact: _Fact) -> bool:
            return fact.key in keys or bool(_member_sheets(fact) & wanted)

        held = {key: fact for key, fact in self.held.items() if ours(fact)}
        kept = [fact for fact in self.kept if ours(fact)]
        unwritten = [fact for fact in self.unwritten if ours(fact)]
        named = {sheet for fact in (*held.values(), *kept, *unwritten) for sheet in fact.stale}
        retracted_from = {drawing: item for drawing, item in self.retracted_from.items() if drawing in wanted}
        return replace(
            self,
            written=sum(1 for key, reused in self.outcome.items() if key in keys and not reused),
            reused=sum(1 for key, reused in self.outcome.items() if key in keys and reused),
            retracted=sum(count for _number, count in retracted_from.values()),
            held=held, kept=kept, unwritten=unwritten, retracted_from=retracted_from,
            unreadable={
                drawing: cause for drawing, cause in self.unreadable.items()
                if drawing in wanted or drawing in named or drawing in self.sources or drawing in self.peers
            },
        )

    def block(self) -> dict[str, int]:
        found = {"written": self.written, "reused": self.reused, "retracted": self.retracted}
        if self.unreadable or self.held or self.kept or self.unwritten:
            found["not_refreshed"] = len(self.held) + len(self.kept)
            found["not_written"] = len(self.unwritten)
        return found

    def by_sheet(self) -> dict[str, dict[str, dict[str, int]]]:
        """Unreadable sheet → ``not_refreshed`` / ``not_written`` → fact kind → facts that may depend on it."""

        found: dict[str, dict[str, dict[str, int]]] = {}
        for group, facts in (("not_refreshed", (*self.held.values(), *self.kept)), ("not_written", self.unwritten)):
            for fact in facts:
                if fact.stale_reason:
                    continue
                for drawing in fact.stale:
                    kinds = found.setdefault(drawing, {}).setdefault(group, {})
                    kinds[fact.kind] = kinds.get(fact.kind, 0) + 1
        return found


def _drawing_of(scope: Any) -> str:
    return str(getattr(scope, "drawing_ref", None) or "").removeprefix("drawing:")


def _fact_payload(fact: _Fact, project_ref: str, refs: Mapping[str, str]) -> dict[str, Any]:
    return {
        "stable_key": fact.key,
        "scope": RecordScope(project_ref=project_ref, drawing_ref=f"drawing:{fact.drawing_id}", discipline="structure"),
        "fact_kind": fact.kind,
        "value": fact.value,
        "source_revision_hash": fact.revision_hash,
        "input_refs": tuple(refs[key] for key in fact.input_keys if key in refs),
        "evidence_refs": (),
        "coordinate_system_ref": fact.frame,
    }


def _withdrawn(record: Any) -> bool:
    return _withdrawn_value(record.value)


def _withdrawn_value(value: Any) -> bool:
    value = value if isinstance(value, Mapping) else {}
    return value.get("publication_status") == "withdrawn" or bool(value.get("retired") and set(value) <= _RETIRED_KEYS)


def _record_ref(record: Any) -> str:
    return str(record.to_record()["record_id"])


def _from_ground(record: Any, stale: Iterable[str], reason: str = "") -> _Fact:
    """A Ground revision as a fact of this call, answered from in place of a reading it could not make."""

    value = record.value
    return _Fact(
        str(record.fact_kind), str(record.stable_key), _drawing_of(record.scope),
        dict(value) if isinstance(value, Mapping) else {},
        str(record.source_revision_hash or MEMBER_SOURCE_REVISION),
        frame=record.coordinate_system_ref, stale=tuple(sorted(stale)), stale_reason=reason,
    )


def _own_facts(writer: Any, capability_id: str, project_ref: str, kinds: Sequence[str]) -> Iterator[Any]:
    """This tool's latest Ground revisions of ``kinds`` in this project."""

    for kind in kinds:
        for record in writer.facts_of_kind(kind):
            if record.producer == capability_id and getattr(record.scope, "project_ref", None) == project_ref:
                yield record


def _entities_missing(writer: Any, capability_id: str, build: Any, port: Any, kinds: Sequence[str]) -> dict[str, dict[str, str]]:
    """Drawings this tool has live Ground facts on that the port no longer lists although the
    catalogue or the sheet index still knows them (or the catalogue cannot be read): their
    entities file is missing, which makes them unreadable, not deleted. Returns their catalogue
    number and title and the ``cause`` (``_catalogued``)."""

    found: dict[str, dict[str, str]] = {}
    facts_of_kind = getattr(writer, "facts_of_kind", None)
    if not callable(facts_of_kind):
        return found
    for record in _own_facts(writer, capability_id, build.project_ref, kinds):
        drawing = _drawing_of(record.scope)
        if not drawing or drawing in build.drawings or drawing in found or _withdrawn(record):
            continue
        known = _catalogued(port, drawing)
        if known is None:
            continue
        info, cause = known
        value = record.value if isinstance(record.value, Mapping) else {}
        found[drawing] = {
            "number": str(info.get("number") or value.get("formal_number") or ""),
            "title": str(info.get("title") or value.get("drawing_title") or value.get("view_title") or ""),
            "cause": cause,
        }
    return found


def _catalogued(port: Any, drawing: str) -> tuple[Mapping[str, Any], str] | None:
    """How the port still knows ``drawing``: its catalogue entry (``{}`` when only its sheet index
    is there or the catalogue cannot be read) and the unreadable cause to report; None when unknown."""

    lookup = getattr(port, "drawing_info", None)
    try:
        info = lookup(drawing) if callable(lookup) else None
    except LookupError:
        info = None
    except Exception:  # noqa: BLE001 - a catalogue that cannot be read proves nothing; the facts stay
        return {}, "entities_missing_unchecked"
    if info:
        return info, "entities_missing"
    index = getattr(port, "sheet_index", None)
    if not callable(index):
        return None
    try:
        return ({}, "entities_missing_indexed") if index(drawing) is not None else None
    except Exception:  # noqa: BLE001 - an index that exists but cannot be read still proves the sheet is there
        return {}, "entities_missing_indexed"


def _possible_sources(
    writer: Any, capability_id: str, build: Any, unreadable: Iterable[str], drawings: Mapping[str, Mapping[str, Any]],
) -> dict[str, str]:
    """Unreadable sheets any column instance (column tool) or any marked slab (slab tool) may
    have been read from, each with what that is judged by. Only what is known without reading
    the sheet counts: ``last_reading`` when this tool's live coverage fact of the sheet (its
    last successful reading) has column schedule rows, or marked slabs, occurrences of one or
    a foundation plan view; else ``title`` when its catalogue title names a column schedule
    (柱…表) or a foundation (筏板、承台、底板、防水板、基础 but not 基础顶); else ``unknown``
    when there is neither such a reading nor a title. Any other unreadable sheet is a possible
    dependency only of the facts that cite it or name it as a unit-factor peer."""

    columns = isinstance(build, _ColumnBuild)
    namespace = "ground.column-extraction-coverage" if columns else "ground.slab-extraction-coverage"
    pattern = _SCHEDULE_TITLE if columns else _FOUNDATION_TITLE
    found: dict[str, str] = {}
    for drawing in sorted(unreadable):
        record = writer.latest_fact(stable_id(namespace, build.project_ref, drawing))
        live = record is not None and record.producer == capability_id and not _withdrawn(record)
        value = record.value if live and isinstance(record.value, Mapping) else None
        title = str((drawings.get(drawing) or {}).get("title") or "")
        if value is not None and _lists_sources(value, columns):
            found[drawing] = "last_reading"
        elif pattern.search(title):
            found[drawing] = "title"
        elif value is None and not title:
            found[drawing] = "unknown"
    return found


def _lists_sources(coverage: Mapping[str, Any], columns: bool) -> bool:
    if columns:
        return bool(coverage.get("schedules") or (coverage.get("counts") or {}).get("schedule_rows"))
    return bool(coverage.get("marked_slabs") or coverage.get("occurrences_of")) or any(
        isinstance(view, Mapping) and view.get("view_type") == "foundation_plan" for view in coverage.get("other_views") or ()
    )


def _member_sheets(fact: _Fact) -> set[str]:
    """The sheets a member fact was read on (a marked slab: every sheet it occurs on)."""

    if fact.kind == SLAB_INSTANCE_KIND:
        return {fact.drawing_id, *(item["drawing_id"] for item in fact.value.get("occurrences") or ())}
    return {fact.drawing_id}


def _panel_field(record: Any, project_ref: str) -> str | None:
    """The key of the field a Ground panel was divided from."""

    value = record.value if isinstance(record.value, Mapping) else {}
    view = value.get("view_key")
    return stable_id("ground.slab-field", project_ref, _drawing_of(record.scope), view) if view else None


def _cross_subject_drawing(record: Any) -> str | None:
    value = record.value if isinstance(record.value, Mapping) else {}
    subject = value.get("subject")
    return str(subject.get("drawing_id") or "") or None if isinstance(subject, Mapping) else None


def _scoped_keys(build: Any, drawings: Iterable[str]) -> set[str]:
    """The facts of the reading a call on ``drawings`` writes: those on the drawings (a marked
    slab occurring there, a cross-sheet value for a member there) and, transitively, the facts
    they take as input (a column's schedule rows, a panel's slab field) wherever those are."""

    wanted = set(drawings)
    by_key = {fact.key: fact for fact in build.facts}
    keys = {fact.key for fact in build.facts if _member_sheets(fact) & wanted}
    pending = list(keys)
    while pending:
        fact = by_key.get(pending.pop())
        for key in fact.input_keys if fact is not None else ():
            if key not in keys and key in by_key:
                keys.add(key)
                pending.append(key)
    return keys


def _write(
    writer: Any, context: Any, capability_id: str, build: Any, kinds: Sequence[str],
    lost: Mapping[str, Mapping[str, str]] | None = None,
) -> _Written:
    """Write the whole reading in one batch: unchanged facts are reused, gone ones retracted.

    Nothing is written for a fact that may depend on an unreadable sheet: it stays at its
    current Ground revision (``held``) or, without one, is left out (``unwritten``). A fact
    may depend on the sheets its new value, its current Ground value and its input facts were
    read from (``_fact_drawings``) and on the unreadable sheets the scale reader named as
    possible peers of its unit factors (``_Fact.peers``); a column instance or a marked slab
    also on every unreadable sheet that may hold schedule rows or marked slabs
    (``_possible_sources``); a coverage fact on whatever the facts read on its sheet may
    depend on, and the coverage of a foundation sheet on every such possible source as well:
    a slab marked there may occur on it although nothing marked was read on it.

    This tool's Ground facts the reading no longer yields are retracted, except (``kept``)
    those whose sheets (``_fact_drawings``; for a marked slab also the possible sources)
    include an unreadable one, and the panels of a view whose unit factor this reading could
    not prove: the reader then divides no panels, which says nothing about whether they
    exist (``stale_reason`` ``unit_unresolved``).

    A cross-sheet value may rest on any sheet of the set: while one is unreadable (or the
    completion did not run) none is written and none is retracted (``cross_paused``). One for
    a sheet whose panels are kept for an unproven unit factor stays with them.

    ``outcome``: fact → whether its revision was reused, for the counts of a call on some
    drawings (``_Written.scoped``).
    """

    lost = {str(key): dict(value) for key, value in (lost or {}).items()}
    unreadable = {**build.unreadable, **{drawing: item.get("cause") or "entities_missing" for drawing, item in lost.items()}}
    blocked = set(unreadable)
    columns = isinstance(build, _ColumnBuild)
    member_kind = COLUMN_INSTANCE_KIND if columns else SLAB_INSTANCE_KIND
    coverage_kind = COLUMN_COVERAGE_KIND if columns else SLAB_COVERAGE_KIND
    cross_paused = build.cross.paused or ("unreadable" if blocked else "")
    with _WRITE_LOCK:
        sources = _possible_sources(writer, capability_id, build, blocked, {**build.drawings, **lost}) if blocked else {}
        batch = writer.fact_batch(context=context)
        refs: dict[str, str] = {}
        deps: dict[str, set[str]] = {}
        on_sheet: dict[str, set[str]] = {}
        held: dict[str, _Fact] = {}
        unwritten: list[_Fact] = []
        written = reused = 0
        outcome: dict[str, bool] = {}
        for fact in build.facts:
            if fact.kind == CROSS_SHEET_VALUE_KIND:
                if not cross_paused:
                    ref, was_reused = batch.add(**_fact_payload(fact, build.project_ref, refs))
                    refs[fact.key] = ref
                    outcome[fact.key] = was_reused
                    reused += int(was_reused)
                    written += int(not was_reused)
                continue
            current = writer.latest_fact(fact.key)
            live = current if current is not None and current.producer == capability_id and not _withdrawn(current) else None
            found = _fact_drawings(fact.kind, fact.value, fact.drawing_id) | set(fact.peers)
            if live is not None:
                found |= _fact_drawings(str(live.fact_kind), live.value, _drawing_of(live.scope))
            for key in fact.input_keys:
                found |= deps.get(key, set())
            if fact.kind == member_kind:
                found |= set(sources)
            if fact.kind == coverage_kind:
                found |= on_sheet.get(fact.drawing_id, set())
                if not columns and fact.drawing_id in build.foundation_sheets:
                    found |= set(sources)
            else:
                for sheet in _member_sheets(fact):
                    on_sheet.setdefault(sheet, set()).update(found)
            deps[fact.key] = found
            stale = found & blocked
            if stale:
                if live is None:
                    unwritten.append(replace(fact, stale=tuple(sorted(stale))))
                else:
                    refs[fact.key] = _record_ref(live)
                    held[fact.key] = _from_ground(live, stale)
                continue
            ref, was_reused = batch.add(**_fact_payload(fact, build.project_ref, refs))
            refs[fact.key] = ref
            outcome[fact.key] = was_reused
            reused += int(was_reused)
            written += int(not was_reused)
        unproven = set() if columns else {
            fact.key for fact in build.fields
            if fact.value.get("panel_status") != "panels" and "unit_unresolved" in (fact.value.get("panel_reasons") or ())
        }
        unproven_on = set() if columns else {fact.drawing_id for fact in build.fields if fact.key in unproven}
        kept: list[_Fact] = []
        gone: list[Any] = []
        retired: set[str] = set()
        for record in _own_facts(writer, capability_id, build.project_ref, kinds):
            if record.stable_key in build.by_key:
                continue
            if record.fact_kind == CROSS_SHEET_VALUE_KIND and (cross_paused or _cross_subject_drawing(record) in unproven_on):
                continue
            if _withdrawn(record):
                retired.add(record.stable_key)
                continue
            drawing = _drawing_of(record.scope)
            found = _fact_drawings(str(record.fact_kind), record.value, drawing)
            if record.fact_kind == SLAB_INSTANCE_KIND:
                found |= set(sources)
            field_key = _panel_field(record, build.project_ref) if record.fact_kind == SLAB_PANEL_KIND else None
            if field_key in unproven:
                found |= deps.get(field_key, set())
            stale = found & blocked
            if stale:
                refs[record.stable_key] = _record_ref(record)
                kept.append(_from_ground(record, stale))
            elif field_key in unproven:
                refs[record.stable_key] = _record_ref(record)
                kept.append(_from_ground(record, (drawing,), "unit_unresolved"))
            else:
                gone.append(record)
        retracted_from: dict[str, tuple[str, int]] = {}
        for record in gone:
            batch.add(
                stable_key=record.stable_key,
                scope=record.scope,
                fact_kind=record.fact_kind,
                value=dict(_RETIRED_VALUE),
                source_revision_hash=MEMBER_SOURCE_REVISION,
                input_refs=(),
                evidence_refs=(),
                coordinate_system_ref=record.coordinate_system_ref,
                unit=record.unit,
            )
            retired.add(record.stable_key)
            drawing = _drawing_of(record.scope)
            old = record.value if isinstance(record.value, Mapping) else {}
            number = build.drawings.get(drawing, {}).get("number") or str(old.get("formal_number") or drawing)
            retracted_from[drawing] = (number, retracted_from.get(drawing, ("", 0))[1] + 1)
        batch.commit()
    return _Written(
        refs, written, reused, len(gone), frozenset(retired),
        held=held, kept=kept, unwritten=unwritten, unreadable=unreadable, lost=lost, sources=sources,
        peers=frozenset(sheet for fact in build.facts for sheet in fact.peers) & blocked,
        retracted_from=retracted_from, cross_paused=cross_paused, outcome=outcome,
    )


def _with_ground(build: Any, written: _Written) -> Any:
    """The reading this call answers from: held facts at their Ground revision, kept facts added
    back, and the drawings whose entities file is missing known (see :class:`_Written`)."""

    if not (written.held or written.kept or written.unwritten or written.lost) and written.unreadable == build.unreadable:
        return build
    kept: dict[str, list[_Fact]] = {}
    for fact in written.kept:
        kept.setdefault(fact.kind, []).append(fact)
    dropped = {fact.key for fact in written.unwritten}

    def merged(facts: Iterable[_Fact], kind: str | None = None) -> list[_Fact]:
        return [
            *(written.held.get(fact.key, fact) for fact in facts if fact.key not in dropped),
            *(kept.get(kind, ()) if kind else ()),
        ]

    drawings = {**build.drawings, **written.lost}
    order = dict(build.order)
    if written.lost:
        ids = sorted(drawings, key=lambda drawing: (drawings[drawing].get("number") or "~", drawing))
        order = {drawing: index for index, drawing in enumerate(ids)}

    def sheets(known: Iterable[str], extra: Iterable[str]) -> tuple[str, ...]:
        return tuple(sorted({*known, *extra}, key=lambda drawing: order.get(drawing, len(order))))

    coverage_kind = COLUMN_COVERAGE_KIND if isinstance(build, _ColumnBuild) else SLAB_COVERAGE_KIND
    coverage = {
        drawing: written.held.get(fact.key, fact) for drawing, fact in build.coverage.items() if fact.key not in dropped
    }
    for fact in kept.get(coverage_kind, ()):
        coverage.setdefault(fact.drawing_id, fact)
    changes: dict[str, Any] = {
        "facts": merged(build.facts) + written.kept,
        "coverage": coverage,
        "drawings": drawings,
        "order": order,
        "unreadable": dict(written.unreadable),
    }
    kept_drawings = {fact.drawing_id for fact in written.kept}
    if isinstance(build, _ColumnBuild):
        changes["instances"] = merged(build.instances, COLUMN_INSTANCE_KIND)
        changes["rows"] = merged(build.rows, SCHEDULE_ROW_KIND)
        changes["column_sheets"] = sheets(build.column_sheets, kept_drawings)
        changes["plan_sheets"] = sheets(build.plan_sheets, (fact.drawing_id for fact in kept.get(COLUMN_INSTANCE_KIND, ())))
        changes["schedule_sheets"] = sheets(build.schedule_sheets, (fact.drawing_id for fact in kept.get(SCHEDULE_ROW_KIND, ())))
    else:
        changes["fields"] = merged(build.fields, SLAB_FIELD_KIND)
        changes["panels"] = merged(build.panels, SLAB_PANEL_KIND)
        changes["instances"] = merged(build.instances, SLAB_INSTANCE_KIND)
        changes["slab_sheets"] = sheets(build.slab_sheets, kept_drawings)
    return replace(build, **changes)


# --------------------------------------------------------------------------- arguments


class _BadInput(ValueError):
    """An argument the tool cannot use; reported as ``invalid_args``."""

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.details = details


@dataclass
class _Args:
    result_kind: str
    drawings: tuple[str, ...] = ()
    mark: str | None = None
    mark_key: str | None = None
    elevation: float | None = None
    level: str | None = None
    level_key: str | None = None
    classification: str | None = None
    include_geometry: bool = False
    fact_refs: tuple[str, ...] = ()
    expand_limit: int | None = None
    page: int = 1
    limit: int = PAGE_LIMIT_DEFAULT
    requested_limit: int | None = None
    limit_cap: int = PAGE_LIMIT_MAX
    definitions_brief: bool = False

    def query(self) -> dict[str, Any]:
        """This query's arguments, for a next-page hint."""

        found = {
            DRAWING_IDS_FIELD: list(self.drawings) or None,
            "mark": self.mark,
            "elevation_m": self.elevation,
            "level": self.level,
            "result_kind": self.result_kind,
            "classification": self.classification,
            "include_geometry": True if self.include_geometry else None,
            "limit": self.limit if self.requested_limit is not None else None,
        }
        return {key: value for key, value in found.items() if value is not None}

    def filtered(self) -> bool:
        return bool(self.drawings) or any(value is not None for value in (self.mark, self.elevation, self.level, self.classification))


def _whole(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _parse_args(arguments: Mapping[str, Any], schema: Mapping[str, Any], kinds: Sequence[str]) -> _Args:
    allowed = schema["properties"]
    unknown = sorted(str(name) for name in arguments if name not in allowed)
    if unknown:
        raise _BadInput(f"不支持的参数：{'、'.join(unknown)}。", allowed=sorted(allowed))
    args = _Args(result_kind=kinds[0])

    def text(name: str) -> str | None:
        value = arguments.get(name)
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise _BadInput(f"{name} 必须是非空字符串。")
        return value.strip()

    drawings = arguments.get(DRAWING_IDS_FIELD)
    if drawings is not None:
        if not isinstance(drawings, (list, tuple)) or not all(isinstance(item, str) and item.strip() for item in drawings):
            raise _BadInput(f"{DRAWING_IDS_FIELD} 必须是图号字符串数组，如 [\"582E3\"] 或 [\"10/33\"]。")
        args.drawings = tuple(dict.fromkeys(item.strip() for item in drawings))
    args.mark = text("mark")
    if args.mark is not None:
        args.mark_key = mark_key(args.mark) or "".join(args.mark.split()).upper()
    if arguments.get("elevation_m") is not None:
        value = arguments["elevation_m"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise _BadInput("elevation_m 必须是以米为单位的数值。")
        args.elevation = float(value)
    if "level" in allowed:
        args.level = text("level")
        if args.level is not None:
            args.level_key = level_name_key(args.level)
            if not args.level_key:
                raise _BadInput(f"level「{args.level}」不是可识别的标高名称。")
    kind = arguments.get("result_kind")
    if kind is not None:
        if kind not in kinds:
            raise _BadInput(f"result_kind 只能是 {' | '.join(kinds)}。")
        args.result_kind = kind
    if "classification" in allowed and arguments.get("classification") is not None:
        if arguments["classification"] not in SLAB_CLASSIFICATIONS:
            raise _BadInput(f"classification 只能是 {' | '.join(SLAB_CLASSIFICATIONS)}。")
        args.classification = arguments["classification"]
    if arguments.get("include_geometry") is not None:
        if not isinstance(arguments["include_geometry"], bool):
            raise _BadInput("include_geometry 必须是 true 或 false。")
        args.include_geometry = arguments["include_geometry"]
    refs = arguments.get("fact_refs")
    if refs is not None:
        if not isinstance(refs, (list, tuple)) or not all(isinstance(ref, str) and ref.strip() for ref in refs):
            raise _BadInput("fact_refs 必须是 fact_ref 字符串列表。")
        args.fact_refs = tuple(dict.fromkeys(ref.strip() for ref in refs))
    for name in ("page", "limit"):
        if arguments.get(name) is None:
            continue
        number = _whole(arguments[name])
        if number is None or number < 1:
            raise _BadInput(f"{name} 必须是不小于 1 的整数。")
        if name == "page":
            args.page = number
        else:
            args.requested_limit = number
    if args.result_kind == "panels" and args.include_geometry:
        args.limit_cap = PANEL_GEOMETRY_LIMIT_MAX
    args.limit = min(args.requested_limit or args.limit, args.limit_cap)
    return args


# --------------------------------------------------------------------------- page assembly


@dataclass
class _Run:
    """One call: the reading, its refs in Ground, the arguments and the overlay ledger.

    ``lookup``: the value of a Ground revision by ref (``_revision_reader``), for checking an
    older revision a ``fact_refs`` entry asks for; None when the call has no Ground to read.
    """

    capability_id: str
    build: Any
    written: _Written
    args: _Args
    project_ref: str
    drawing: str | None
    ledger: _AssistLedger
    warnings: list[str] = field(default_factory=list)
    hints: list[dict[str, Any]] = field(default_factory=list)
    cited: list[str] = field(default_factory=list)
    lookup: Callable[[str], Mapping[str, Any] | None] | None = None
    cross_values: dict[str, dict[str, Any]] = field(default_factory=dict)
    cross_gaps: dict[str, dict[str, Any]] = field(default_factory=dict)
    scope: frozenset[str] | None = None  # every drawing the call names; None: the whole set

    def ref(self, key: str | None) -> str | None:
        found = self.written.refs.get(key) if key else None
        if found and found not in self.cited:
            self.cited.append(found)
        return found

    def number(self, drawing: str | None) -> str | None:
        if not drawing:
            return None
        return self.build.drawings.get(drawing, {}).get("number") or drawing

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    def hint(self, tool: str, why: str, args: Mapping[str, Any] | None = None) -> None:
        item: dict[str, Any] = {"tool": tool, "why": why}
        if args:
            item["args"] = dict(args)
        self.hints.append(item)


def _num(value: Any) -> str:
    return f"{value:g}" if isinstance(value, float) else str(value)


def _numbers(run: _Run, drawings: Iterable[str]) -> list[str]:
    return [run.number(drawing) or drawing for drawing in drawings]


def _scope_text(run: _Run, everything: str, *, at: str = "") -> str:
    return run.number(run.drawing) + at if run.drawing else everything


def _drawings_block(run: _Run, drawings: Iterable[str]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for drawing in drawings:
        number = run.number(drawing)
        if number and number not in found:
            found[number] = _slim({"drawing_id": drawing, "title": run.build.drawings.get(drawing, {}).get("title")})
    return found


def _page_items(items: Sequence[Any], args: _Args) -> tuple[list[Any], int, bool]:
    start = (args.page - 1) * args.limit
    return list(items[start:start + args.limit]), len(items), start + args.limit < len(items)


def _limit_warnings(args: _Args, more: str = "") -> list[str]:
    found = limit_warnings(args.requested_limit or 0, args.limit_cap, more=more)
    if found and args.limit_cap < PAGE_LIMIT_MAX:
        found.append(f"带 include_geometry 的板区格每页最多 {args.limit_cap} 条（轮廓点串较长）。")
    return found


def _paging_notes(run: _Run, total: int, shown: int, more: bool) -> None:
    args = run.args
    if args.requested_limit is not None and args.requested_limit > args.limit_cap:
        run.warnings[:0] = _limit_warnings(args, more=f"继续翻页请用 page = {args.page + 1}。" if more else "")
    if more:
        remaining = total - (args.page - 1) * args.limit - shown
        run.hints.insert(0, {
            "tool": run.capability_id,
            "why": f"还有 {remaining} 条未显示，翻到第 {args.page + 1} 页",
            "args": {**args.query(), "page": args.page + 1},
        })
    elif not shown and total:
        pages = -(-total // args.limit)
        run.warn(f"page {args.page} 超出范围：共 {total} 条、{pages} 页。")


_SOURCE_BASIS = {
    (True, "last_reading"): "上次成功读取时它上面有柱表",
    (True, "title"): "图名「{title}」是柱表图",
    (True, "unknown"): "读不到它的图名，Ground 里也没有它上次的读取记录，只能按可能有柱表处理",
    (False, "last_reading"): "上次成功读取时它上面有编号板、编号板的出现位置或基础平面",
    (False, "title"): "图名「{title}」是基础或筏板类图",
    (False, "unknown"): "读不到它的图名，Ground 里也没有它上次的读取记录，只能按可能有编号板处理",
}
_RESULT_FACT_KINDS = {
    (COLUMN_EXTRACTOR_ID, "instances"): (COLUMN_INSTANCE_KIND,),
    (COLUMN_EXTRACTOR_ID, "types"): (COLUMN_INSTANCE_KIND, SCHEDULE_ROW_KIND),
    (COLUMN_EXTRACTOR_ID, "schedule_rows"): (SCHEDULE_ROW_KIND,),
    (SLAB_EXTRACTOR_ID, "fields"): (SLAB_FIELD_KIND,),
    (SLAB_EXTRACTOR_ID, "panels"): (SLAB_PANEL_KIND,),
    (SLAB_EXTRACTOR_ID, "instances"): (SLAB_INSTANCE_KIND,),
}


def _kinds_text(kinds: Mapping[str, int]) -> str:
    return "、".join(f"{kinds[kind]} {noun}" for kind, noun in _KIND_NOUNS.items() if kinds.get(kind))


def _write_block(run: _Run) -> dict[str, Any]:
    """``data.write``: counts of this call's write; ``by_sheet`` says, per unreadable sheet, how
    many facts that may depend on it were not refreshed or not written."""

    block: dict[str, Any] = run.written.block()
    by_sheet = run.written.by_sheet()
    if by_sheet:
        block["by_sheet"] = {
            run.number(drawing): {group: sum(kinds.values()) for group, kinds in groups.items()}
            for drawing, groups in sorted(by_sheet.items(), key=lambda item: run.build.order.get(item[0], 0))
        }
    unit = sum(1 for fact in run.written.kept if fact.stale_reason == "unit_unresolved")
    if unit:
        block["unit_unresolved_kept"] = unit
    return block


def _unreadable_warnings(run: _Run) -> None:
    """One warning per unreadable sheet that facts may depend on or that may hold schedule rows
    or marked slabs: why, and how many facts were not refreshed or not written; one more for
    all the others."""

    written, build = run.written, run.build
    columns = run.capability_id == COLUMN_EXTRACTOR_ID
    tally = written.by_sheet()
    quiet: list[str] = []
    for drawing in sorted(build.unreadable, key=lambda item: build.order.get(item, 0)):
        cause = _UNREADABLE_TEXT.get(build.unreadable[drawing], build.unreadable[drawing])
        groups = tally.get(drawing) or {}
        if not groups and drawing not in written.sources and drawing not in written.peers:
            quiet.append(f"{run.number(drawing)}（{cause}）")
            continue
        parts = [f"sheet_unreadable：{run.number(drawing)}（{cause}）读取失败，本次未处理"]
        basis = written.sources.get(drawing)
        if basis:
            title = build.drawings.get(drawing, {}).get("title") or ""
            parts.append(
                _SOURCE_BASIS[(columns, basis)].format(title=title)
                + ("，所有柱实例都可能引用它的柱表行" if columns else "，所有编号板都可能出现在它上面")
            )
        if drawing in written.peers:
            parts.append("读图库把它列为借用绘图比例时可能的邻图（peer_sheet_unreadable），比例借自邻图的视图上的事实都可能依赖它")
        if groups.get("not_refreshed"):
            parts.append(f"可能依赖它的 {_kinds_text(groups['not_refreshed'])}本次未更新，Ground 里已有的仍是当前修订（卡片标 not_refreshed）")
        if groups.get("not_written"):
            parts.append(f"可能依赖它的 {_kinds_text(groups['not_written'])}，Ground 里还没有，本次不写入、不列出（计入 write.not_written）")
        if not groups:
            parts.append(f"本次读到的事实都不依赖它，但它上面可能有的{'柱表行' if columns else '编号板'}本次读不到，不能断定没有")
        run.warn("；".join(parts) + "。")
    if quiet:
        run.warn(
            f"sheet_unreadable：{'、'.join(quiet)}读取失败，本次未处理；图上的内容本次读不到，不能断定没有。"
            f"按 Ground 里上次的读取记录和图名推断它上面没有{'柱表' if columns else '编号板，也不是基础平面'}，"
            "本次读到的事实和 Ground 里本工具的事实都不依赖它。"
        )


def _retracted_text(run: _Run) -> str:
    """The retraction warning with the drawings the retracted facts were on: those no longer
    listed at all first, at most ``LISTED_PER_WARNING`` drawings."""

    written, build = run.written, run.build
    ordered = sorted(
        written.retracted_from.items(),
        key=lambda item: (item[0] in build.drawings, build.order.get(item[0], 0), item[0]),
    )
    where = "、".join(
        f"{number} {count} 条" + ("" if drawing in build.drawings else "（图目录清单里已没有这张图）")
        for drawing, (number, count) in ordered[:LISTED_PER_WARNING]
    )
    if len(ordered) > LISTED_PER_WARNING:
        where += f" 等 {len(ordered)} 张图"
    return f"retracted：本次读取不再得到 {written.retracted} 条旧事实，已为它们写入撤回修订：{where}。"


def _unit_kept_warning(run: _Run) -> None:
    counts: dict[str, int] = {}
    for fact in run.written.kept:
        if fact.stale_reason == "unit_unresolved" and (not run.drawing or fact.drawing_id == run.drawing):
            counts[fact.drawing_id] = counts.get(fact.drawing_id, 0) + 1
    if counts:
        where = "、".join(
            f"{run.number(drawing)} 的 {count} 个" for drawing, count in sorted(counts.items(), key=lambda item: run.build.order.get(item[0], 0))
        )
        run.warn(
            f"unit_unresolved_kept：{where}区格所在视图的绘图比例本次未能证明，读图库没有划分区格；这不说明区格不存在，"
            "它们没有撤回，保持 Ground 里的当前修订（卡片标 not_refreshed，not_refreshed_reason 为 unit_unresolved），"
            "数值是比例上次得到证明时读到的。"
        )


def _unwritten_in_scope(run: _Run) -> list[_Fact]:
    """Facts of the query's result kind (on its drawing) that may depend on an unreadable sheet
    and that Ground does not have yet: not written and not listed (see ``_write``)."""

    if run.args.fact_refs:
        return []
    kinds = _RESULT_FACT_KINDS.get((run.capability_id, run.args.result_kind), ())
    return [fact for fact in run.written.unwritten if fact.kind in kinds and (not run.drawing or _on_sheet(fact, run.drawing))]


def _hidden_text(run: _Run, hidden: Sequence[_Fact]) -> str:
    kinds: dict[str, int] = {}
    for fact in hidden:
        kinds[fact.kind] = kinds.get(fact.kind, 0) + 1
    sheets = sorted({sheet for fact in hidden for sheet in fact.stale}, key=lambda item: run.build.order.get(item, 0))
    return (
        f"{_scope_text(run, '全项目', at=' 上')}另有 {_kinds_text(kinds)}可能依赖读取失败的 {'、'.join(_numbers(run, sheets))}，"
        "Ground 里还没有"
    )


def _finish(
    run: _Run,
    summary: str,
    data: dict[str, Any],
    items: Sequence[Mapping[str, Any]],
    *,
    total: int,
    more: bool,
    truncated: bool = False,
    reason: str | None = None,
    recovery: str | None = None,
) -> dict[str, Any]:
    """The envelope of a page: ``more`` when a next page exists, ``truncated`` when items were
    left out without one (fact_refs not expanded)."""

    args = run.args
    data["items"] = list(items)
    data["assist"] = run.ledger.block()
    data["write"] = _write_block(run)
    for text in run.ledger.warnings():
        run.warn(text)
    for drawing, texts in (getattr(run.build, "warnings", None) or {}).items():
        if not run.drawing or drawing == run.drawing:
            for text in texts:
                run.warn(text)
    if run.written.retracted:
        run.warn(_retracted_text(run))
    _unreadable_warnings(run)
    _unit_kept_warning(run)
    stale = sum(1 for item in items if item.get("not_refreshed") and not item.get("not_refreshed_reason"))
    if stale:
        run.warn(
            f"not_refreshed：本页 {stale} 条可能依赖读取失败的图，给出的是 Ground 里的当前修订，本次没有重新读取；"
            "各条的 not_refreshed 列出那些读取失败的图。"
        )
    hidden = _unwritten_in_scope(run)
    if hidden:
        if isinstance(data.get("counts"), dict):
            data["counts"]["not_written"] = len(hidden)
        if items:
            run.warn(f"not_written：{_hidden_text(run, hidden)}，本次不写入、不列出，也不计入 total；这些图恢复后再查。")
            summary = summary.removesuffix("。") + f"；{_scope_text(run, '全项目', at=' 上')}另有 {len(hidden)} 条未写入、未列出（见 warnings）。"
    own = [str(item["fact_ref"]) for item in items if item.get("fact_ref")]
    emitted = list(dict.fromkeys([*own, *run.cited]))[:EMITTED_REFS_MAX]
    refs = {"facts": emitted} if emitted else None
    page = {"page": args.page, "limit": args.limit, "next": args.page + 1 if more else None}
    hints = run.hints[:3]
    if not items:
        if reason:
            data["reason"] = reason
        envelope = wrap_empty(
            run.capability_id, summary, data, total=total, refs=refs, page=page,
            warnings=run.warnings, next_hints=hints, recovery_hint=recovery,
        )
    elif more or truncated:
        envelope = wrap_truncated(
            run.capability_id, summary, data, counts={"total": total, "returned": len(items)},
            refs=refs, page=page, warnings=run.warnings, next_hints=hints,
        )
    else:
        envelope = wrap_ok(
            run.capability_id, summary, data, counts={"total": total, "returned": len(items), "truncated": False},
            refs=refs, page=page, warnings=run.warnings, next_hints=hints,
        )
    if isinstance(envelope.get("data"), dict):
        envelope["data"].pop("emitted_fact_refs", None)
    return envelope


def _card(run: _Run, card_of: Callable[[_Fact, str], dict[str, Any]], fact: _Fact, ref: str | None = None) -> dict[str, Any]:
    """A fact's card, marked with the cross-sheet readings of its member for the page's listing;
    one answered from Ground because a sheet it depends on is unreadable says so (and has none:
    completion pauses)."""

    ref = ref or run.ref(fact.key) or ""
    if not fact.stale:
        card = card_of(fact, ref)
        readings = _cross_entries(run, (fact.key,))
        if readings:
            card[_CROSS_MARK] = readings
        return card
    try:
        card = card_of(fact, ref)
    except (KeyError, TypeError, AttributeError, IndexError):
        card = {"fact_ref": ref, "drawing": run.number(fact.drawing_id), "value_shape": "older_reader"}
        run.warn(
            "not_refreshed_shape：有未刷新的事实是旧版读图写入的，字段与当前不同，卡片只给出 fact_ref 和图号；"
            "原值可按 fact_ref 在 Ground 里查看。"
        )
    card["not_refreshed"] = _numbers(run, fact.stale)
    if fact.stale_reason:
        card["not_refreshed_reason"] = fact.stale_reason
    return card


def _revision_number(ref: str) -> int | None:
    _, _, text = str(ref).rpartition("@")
    return int(text) if text.isdigit() else None


def _box_iou(first: Any, second: Any) -> float | None:
    """Intersection over union of two ``[x0, y0, x1, y1]`` boxes; None when either is missing."""

    try:
        ax0, ay0, ax1, ay1 = (float(item) for item in first)
        bx0, by0, bx1, by1 = (float(item) for item in second)
    except (TypeError, ValueError):
        return None
    width = min(ax1, bx1) - max(ax0, bx0)
    height = min(ay1, by1) - max(ay0, by0)
    inter = width * height if width > 0 and height > 0 else 0.0
    union = (ax1 - ax0) * (ay1 - ay0) + (bx1 - bx0) * (by1 - by0) - inter
    if union <= 0:
        return 1.0 if (ax0, ay0, ax1, ay1) == (bx0, by0, bx1, by1) else 0.0
    return inter / union


_PLACED_KINDS = (COLUMN_INSTANCE_KIND, SLAB_PANEL_KIND, SLAB_INSTANCE_KIND)


def _same_place(kind: str, old: Mapping[str, Any], new: Mapping[str, Any]) -> bool | None:
    """Whether an older revision of a placed component's key (``_PLACED_KINDS``) describes the
    component the current one does, or None when that cannot be told.

    The same component is in the same place: a panel in the same view and grid bay whose box
    overlaps the current one by more than half (intersection over union, measured from the
    grid origin or in drawing units, either one); a column instance whose outline box so
    overlaps; a marked slab on the same drawing whose own occurrence (else its mark text) so
    overlaps.
    """

    def overlaps(*pairs: tuple[Any, Any]) -> bool | None:
        ratios = [ratio for ratio in (_box_iou(a, b) for a, b in pairs) if ratio is not None]
        return None if not ratios else any(ratio > PLACEMENT_MIN_IOU for ratio in ratios)

    def bay(value: Mapping[str, Any]) -> Any:
        found = value.get("grid_bay")
        return None if not isinstance(found, Mapping) else canonical_hash({"x": found.get("x"), "y": found.get("y")})

    if kind == SLAB_PANEL_KIND:
        if (old.get("drawing_id"), old.get("view_key")) != (new.get("drawing_id"), new.get("view_key")) or bay(old) != bay(new):
            return False
        return overlaps(
            (old.get("grid_relative_mm"), new.get("grid_relative_mm")),
            ((old.get("geometry") or {}).get("bbox"), (new.get("geometry") or {}).get("bbox")),
        )
    if kind == COLUMN_INSTANCE_KIND:
        return overlaps(((old.get("outline") or {}).get("bbox"), (new.get("outline") or {}).get("bbox")))
    if kind == SLAB_INSTANCE_KIND:
        if old.get("drawing_id") != new.get("drawing_id"):
            return False
        old_source, new_source = old.get("source") or {}, new.get("source") or {}
        if old_source.get("display_bbox") and new_source.get("display_bbox"):
            return overlaps((old_source["display_bbox"], new_source["display_bbox"]))
        return overlaps((old_source.get("bbox"), new_source.get("bbox")))
    return None


def _revision_entry(run: _Run, fact: _Fact, ref: str, current: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """For a ref to another revision than the current one: its ``missing_refs`` entry, or None
    when the current card may answer it (a bare key with no ``@``, the same revision number, a
    fact that is the same thing at every revision, i.e. schedule row, field or coverage, or a
    component in the same place); and what to add to that card (``_shape_change``)."""

    if "@" not in ref:
        return None, {}
    requested, latest = _revision_number(ref), _revision_number(current)
    if requested is None or latest is None or not 1 <= requested <= latest:
        return {"fact_ref": ref, "reason": "revision_not_found"}, {}
    if requested == latest or fact.kind not in _PLACED_KINDS:
        return None, {}
    old = run.lookup(ref) if run.lookup is not None else None
    place = _same_place(fact.kind, old, fact.value) if isinstance(old, Mapping) and not _withdrawn_value(old) else None
    if place:
        return None, _shape_change(fact, old)
    old = old if isinstance(old, Mapping) else {}
    entry: dict[str, Any] = {
        "fact_ref": ref,
        "reason": "superseded_moved" if place is False else "superseded_unverified",
        "drawing": old.get("formal_number") or run.number(old.get("drawing_id") or fact.drawing_id),
    }
    if fact.kind == SLAB_PANEL_KIND:
        entry["view"] = None if old.get("view_key") in (None, "primary") else old.get("view_key")
        entry["bay"] = _bay_text(old.get("grid_bay"))
        entry["bbox"] = _box((old.get("geometry") or {}).get("bbox"), 1)
    elif fact.kind == COLUMN_INSTANCE_KIND:
        entry["mark"] = (old.get("mark") or {}).get("value")
        entry["grid"] = (old.get("grid") or {}).get("label")
        entry["bbox"] = _box((old.get("outline") or {}).get("bbox"), 1)
    else:
        entry["mark"] = old.get("mark")
    entry["overlapping_refs"] = _overlapping_refs(run, fact, old)
    return _slim(entry), {}


def _shape_change(fact: _Fact, old: Mapping[str, Any]) -> dict[str, Any]:
    """``shape_changed`` with the requested revision's ``requested_bbox`` (a panel's also its
    ``requested_area_m2``) when they differ from the current card's ``bbox`` and ``area_m2``."""

    if fact.kind == SLAB_PANEL_KIND:
        before, after = old.get("geometry") or {}, fact.value.get("geometry") or {}
        found = {"requested_bbox": _box(before.get("bbox"), 1), "requested_area_m2": before.get("area_m2")}
        changed = found["requested_bbox"] != _box(after.get("bbox"), 1) or found["requested_area_m2"] != after.get("area_m2")
    elif fact.kind == COLUMN_INSTANCE_KIND:
        found = {"requested_bbox": _box((old.get("outline") or {}).get("bbox"), 1)}
        changed = found["requested_bbox"] != _box((fact.value.get("outline") or {}).get("bbox"), 1)
    else:
        return {}
    return _slim({"shape_changed": True, **found}) if changed else {}


def _overlapping_refs(run: _Run, fact: _Fact, old: Mapping[str, Any]) -> list[str]:
    """Refs of the current components of ``fact``'s kind whose box overlaps the older revision's
    on its drawing (a panel's also in its view), the requested key's own included, most
    overlapping first, at most ``OVERLAPPING_REFS_LISTED``."""

    drawing = old.get("drawing_id")
    if fact.kind == SLAB_PANEL_KIND:
        box = (old.get("geometry") or {}).get("bbox")
        boxes = [
            (other.key, (other.value.get("geometry") or {}).get("bbox")) for other in run.build.panels
            if (other.drawing_id, other.value.get("view_key")) == (drawing, old.get("view_key"))
        ]
    elif fact.kind == COLUMN_INSTANCE_KIND:
        box = (old.get("outline") or {}).get("bbox")
        boxes = [(other.key, (other.value.get("outline") or {}).get("bbox")) for other in run.build.instances if other.drawing_id == drawing]
    else:
        source = old.get("source") or {}
        box = source.get("display_bbox") or source.get("bbox")
        boxes = [
            (other.key, item.get("bbox")) for other in run.build.instances
            for item in other.value.get("occurrences") or () if item.get("drawing_id") == drawing
        ]
    if not drawing or box is None:
        return []
    ranked: dict[str, float] = {}
    for key, other in boxes:
        ratio = _box_iou(box, other)
        if ratio:
            ranked[key] = max(ratio, ranked.get(key, 0.0))
    ordered = [key for key in sorted(ranked, key=lambda key: (-ranked[key], key)) if run.written.refs.get(key)]
    return [str(run.ref(key)) for key in ordered[:OVERLAPPING_REFS_LISTED]]


def _expand_refs(run: _Run, card_of: Callable[[_Fact, str], dict[str, Any]], namespaces: Sequence[str]) -> dict[str, Any]:
    """``fact_refs``: the cards of exactly these facts, at their current revision.

    A ref to an older revision gets the current card (with ``requested_ref``, and
    ``_shape_change``) only when the older revision is in the same place (``_same_place``).
    Otherwise the key now names another component, or that cannot be checked: the ref is
    listed in ``missing_refs`` with reason ``superseded_moved`` or ``superseded_unverified``,
    where the older revision was and the current components overlapping it
    (``overlapping_refs``). A revision the key never had is ``revision_not_found``.
    """

    args = run.args
    requested = list(args.fact_refs)
    if (
        any(value is not None for value in (args.mark, args.elevation, args.level, args.classification))
        or args.requested_limit is not None or args.page != 1
    ):
        run.warn("给了 fact_refs：mark、elevation_m 等过滤条件和翻页参数已忽略。")
    count = min(FACT_REFS_MAX, args.expand_limit or FACT_REFS_MAX)
    if len(requested) > FACT_REFS_MAX:
        run.warn(
            f"fact_refs 共 {len(requested)} 个，超过单次上限 {FACT_REFS_MAX}，只展开了前 {count} 个；"
            f"其余 {len(requested) - count} 个请分批再展开（见 data.unexpanded_refs）。"
        )
    expanded, unexpanded = requested[:count], requested[count:]
    cards: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    superseded = 0
    for ref in expanded:
        key = _ref_key(ref)
        fact = run.build.by_key.get(key)
        current = run.written.refs.get(key)
        if fact is None or current is None:
            if key in run.written.retired:
                reason = "retired"
            elif key.split(":", 1)[0] in namespaces:
                reason = "not_found"
            else:
                reason = "not_this_tool"
            missing.append({"fact_ref": ref, "reason": reason})
            continue
        extra: dict[str, Any] = {}
        if ref != current:
            entry, extra = _revision_entry(run, fact, ref, current)
            if entry is not None:
                missing.append(entry)
                continue
        card = {"fact_kind": fact.kind, **_card(run, card_of, fact, run.ref(key) or current)}
        if "@" in ref and _revision_number(ref) != _revision_number(current):
            card.update({"requested_ref": ref, **extra})
            superseded += 1
        cards.append(card)
    if superseded:
        run.warn(
            f"{superseded} 个 fact_ref 已有更新的修订，返回的是当前修订（原 ref 见 requested_ref）；"
            "柱、区格、编号板只在位置与请求的修订一致（同一轴网区格或同一张图，外框重叠过半）时这样返回，数值和外形以当前卡片为准"
            "（外框变了的卡片标 shape_changed，请求的修订的外框见 requested_bbox）。"
        )
    moved = [entry for entry in missing if entry["reason"] in ("superseded_moved", "superseded_unverified")]
    if moved:
        run.warn(
            f"superseded_moved：{len(moved)} 个 fact_ref 请求的是旧修订，这个键的当前修订已是另一处构件"
            "（superseded_moved：位置不同）或无法核对位置（superseded_unverified），所以没有给卡片，也不要改用这个键的当前修订；"
            "条目里的 overlapping_refs 是现在与旧修订外框有重叠的构件（重叠多的在前，可能含这个键的当前修订），可以展开核对；"
            "没有时请按 missing_refs 里的图号、轴网区格和 bbox 重新查询，取得现在对应的 fact_ref。"
        )
        first = moved[0]
        hint_args = {DRAWING_IDS_FIELD: [first.get("drawing")]}
        if run.capability_id == SLAB_EXTRACTOR_ID and first.get("bay"):
            hint_args["result_kind"] = "panels"
        elif first.get("mark"):
            hint_args["mark"] = first["mark"]
        run.hint(run.capability_id, f"按图号重新查询 {first['fact_ref']} 所指构件现在的 fact_ref", _slim(hint_args))
    if len(missing) > len(moved):
        run.warn(
            f"{len(missing) - len(moved)} 个 fact_ref 没有展开（retired = 已撤回，not_found = 本工具没有该事实，"
            "not_this_tool = 不是本工具写的事实，revision_not_found = 这个键没有该修订），见 missing_refs。"
        )
    data: dict[str, Any] = {"result_kind": "fact_refs", "missing_refs": missing}
    if unexpanded:
        data["unexpanded_refs"] = unexpanded
    values, _ = _cross_listing(run, cards, 1)
    if values:
        data["cross_sheet_values"] = values
    if any(card["fact_kind"] == SLAB_PANEL_KIND for card in cards):
        data["card_defaults"] = dict(PANEL_CARD_DEFAULTS)
    data["drawings"] = _drawings_block(run, [run.build.by_key[_ref_key(card["fact_ref"])].drawing_id for card in cards])
    summary = f"按 fact_refs 展开 {len(cards)} 条事实（共请求 {len(requested)} 个）"
    if missing:
        summary += f"，{len(missing)} 个找不到（见 missing_refs）"
    if unexpanded:
        summary += f"，{len(unexpanded)} 个本次没有展开（见 unexpanded_refs）"
    return _finish(
        run, summary + "。", data, cards, total=len(requested), more=False, truncated=bool(unexpanded),
        reason="fact_refs_not_found" if not cards else None,
        recovery="这些 fact_ref 都不是本工具的当前事实；不带 fact_refs 重新查询可拿到当前的 fact_ref。" if not cards else None,
    )


# --------------------------------------------------------------------------- cross-sheet values

# Readings a card's member has, until the page lists them (``_cross_listing`` removes it).
_CROSS_MARK = "_cross_readings"


def _clip(text: Any, limit: int = CROSS_TEXT_MAX) -> str:
    raw = " ".join(str(text or "").split())
    return raw if len(raw) <= limit else raw[: limit - 1] + "…"


def _end_text(end: Any) -> str | None:
    """A level end as written: its text, else its name, else its number."""

    if not isinstance(end, Mapping):
        return None
    if end.get("raw"):
        return str(end["raw"])
    if end.get("name"):
        return str(end["name"])
    return f"{float(end['value_m']):.3f}" if end.get("value_m") is not None else None


def _segment_entry(segment: Mapping[str, Any]) -> dict[str, Any]:
    level = segment.get("level") or {}
    return _slim({"from": _end_text(level.get("lower")), "to": _end_text(level.get("upper")), "value": segment.get("value")})


def _cross_notes(number: Callable[[Any], str], value: Mapping[str, Any]) -> list[str]:
    """What has to be said along with a value: its flags in words and the clauses the resolution
    copies along (以…为准 next to the source, 总说明未区分单体)."""

    notes = [_CROSS_FLAG_TEXT[flag] for flag in value.get("flags") or () if flag in _CROSS_FLAG_TEXT]
    for note in value.get("notes") or ():
        if not isinstance(note, Mapping) or not note.get("text"):
            continue
        text = _clip(note["text"])
        if note.get("kind") == "precedence":
            text = f"另注（{note.get('formal_number') or number(note.get('drawing_id'))}）：{text}"
        notes.append(text)
    return list(dict.fromkeys(notes))


def _cross_stated(value: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The statements a value was read from, or those that disagree in a conflict."""

    statements = [item for item in value.get("statements") or () if isinstance(item, Mapping)]
    roles = ("source",) if value.get("status") == "resolved" else ("source", "conflicting")
    return [item for item in statements if item.get("role") in roles] or statements


def _cross_text(number: Callable[[Any], str], value: Mapping[str, Any]) -> str:
    """A cross-sheet value in a card's words, with the drawings it was read from:
    ``混凝土 C40（01/33）``; a conflict names every drawing that disagrees and no value."""

    prop = str(value.get("property") or "")
    label = _CROSS_SHORT_LABELS.get(prop) or _CROSS_PROPERTY_LABELS.get(prop, prop)
    numbers = list(dict.fromkeys(
        str(item.get("formal_number") or number(item.get("drawing_id"))) for item in _cross_stated(value)
    ))
    if value.get("status") != "resolved":
        where = "、".join(numbers[:3]) + (f" 等 {len(numbers)} 张图" if len(numbers) > 3 else "")
        return f"{label} 多处说法不一，待确认（{where}）"
    where = (numbers[0] if numbers else "") + (f" 等 {len(numbers)} 张图" if len(numbers) > 1 else "")
    if value.get("value") is not None:
        return f"{label} {value['value']}（{where}）"
    pieces = "，".join(
        f"{piece.get('from') or '…'}–{piece.get('to') or '…'} {piece.get('value')}"
        for piece in map(_segment_entry, value.get("segments") or ())
    )
    return f"{label} 分段 {pieces}（{where}）"


def _cross_detail(number: Callable[[Any], str], value: Mapping[str, Any]) -> dict[str, Any]:
    """What a cross-sheet value rests on (design 5.4): the text and handles it was read from and
    the rule, a segmented value piece by piece, every statement of a conflict with its role."""

    head: dict[str, Any] = {"property": value.get("property"), "status": value.get("status")}
    if value.get("status") == "resolved":
        stated = _cross_stated(value)
        first = stated[0] if stated else {}
        drawing = first.get("drawing_id")
        head["value"] = value.get("value")
        rest: dict[str, Any] = {
            "segments": None if value.get("value") is not None else [_segment_entry(item) for item in value.get("segments") or ()],
            "raw": _clip(first.get("text")),
            "source_drawing_id": drawing,
            "source_formal_number": first.get("formal_number") or number(drawing),
            "handles": _handles(*(item.get("handles") for item in stated if item.get("drawing_id") == drawing))[:CARD_HANDLES_MAX],
            "also_on": list(dict.fromkeys(
                str(item.get("formal_number") or number(item.get("drawing_id"))) for item in stated
                if item.get("drawing_id") != drawing
            )),
        }
    else:
        head["value"] = None
        # The same words on one drawing (a mark written at eight columns) are one statement
        # with all its handles.
        said: dict[tuple[Any, ...], dict[str, Any]] = {}
        for item in value.get("statements") or ():
            if not isinstance(item, Mapping):
                continue
            entry = {
                "drawing": item.get("formal_number") or number(item.get("drawing_id")),
                "value": item.get("value"),
                "text": _clip(item.get("text")),
                "role": _ROLE_TEXT.get(str(item.get("role")), item.get("role")),
                "applies": _APPLICABILITY_TEXT.get(str(item.get("applicability")), item.get("applicability")),
            }
            listed = said.setdefault(tuple(entry.values()), {**entry, "handles": []})
            listed["handles"] = _handles(listed["handles"], item.get("handles"))
        rest = {
            "statements": [
                _slim({**entry, "handles": entry["handles"][:CARD_HANDLES_MAX]}) for entry in said.values()
            ],
        }
    rest.update({"provenance": "cross_sheet", "basis": value.get("rule"), "notes": _cross_notes(number, value)})
    return {**head, **_slim(rest)}


def _cross_hidden(value: Mapping[str, Any]) -> bool:
    """A disagreement the sheets' readers found themselves (``R2.local_conflict``: a plan mark
    against its schedule detail, two values of one slab): the page has it in ``conflicts``."""

    return value.get("rule") == "R2.local_conflict"


def cross_value_entry(value: Mapping[str, Any], number: Callable[[Any], str] = str) -> dict[str, Any] | None:
    """A stored ``cross_sheet_value`` as these tools list it (``text``, what it rests on, the
    rule), for another tool showing one; ``None`` for a disagreement the readers found
    themselves, which the tools report as a conflict of the member. ``number`` gives a
    drawing's formal number where a statement has none."""

    if _cross_hidden(value):
        return None
    return {"text": _cross_text(number, value), **_cross_detail(number, value)}


def cross_value_subject(value: Mapping[str, Any], number: Callable[[Any], str] = str) -> str:
    """The member(s) a stored ``cross_sheet_value`` is for, in words: ``08/33 柱 KZ-1、KZ-2 等（共 12 根）``."""

    subject = value.get("subject") or {}
    formal = subject.get("formal_number") or number(subject.get("drawing_id")) or str(subject.get("drawing_id") or "")
    return _subject_text(
        str(subject.get("kind") or ""), formal, str(subject.get("label") or ""), list(subject.get("members") or ()),
        int(subject.get("count") or 0),
    )


def _gap_hidden(gap: Any) -> bool:
    """A gap on a disagreement the sheet's reader found (two values of one attribute) with no
    candidate from another sheet: the page has it in ``conflicts``."""

    return gap.kind == GAP_VALUE_CONFLICT and all(
        item.drawing_id == gap.subject.drawing_id for item in gap.resolution.candidates
    )


def _cross_shown(run: _Run, index: int) -> bool:
    cross = run.build.cross
    fact_key = cross.fact_of.get(index)
    if fact_key is None:
        gap = cross.gaps[index]
        return gap.resolution.status not in (STATUS_RESOLVED, STATUS_CONFLICT) and not _gap_hidden(gap)
    fact = run.build.by_key.get(fact_key)
    return fact is not None and bool(run.written.refs.get(fact_key)) and not _cross_hidden(fact.value)


def _cross_entries(run: _Run, keys: Iterable[str]) -> list[str]:
    """The readings of these members' (one card's) cross-sheet values and unresolved gaps, each
    registered once for the page's listings; a value with the facts read from it there (a band
    of schedule rows, forty slabs under one note), a gap rendered without its subject."""

    cross = run.build.cross
    found: list[str] = []
    for index in dict.fromkeys(index for key in keys for index in cross.items.get(key, ())):
        if not _cross_shown(run, index):
            continue
        fact_key = cross.fact_of.get(index)
        if fact_key is None:
            entry = _gap_entry(run, cross.gaps[index])
            reading = "gap:" + canonical_hash(entry)
            run.cross_gaps.setdefault(reading, entry)
        else:
            fact = run.build.by_key[fact_key]
            detail = {"text": _cross_text(run.number, fact.value), **_cross_detail(run.number, fact.value)}
            reading = canonical_hash(detail)
            if reading not in run.cross_values:
                run.cross_values[reading] = {"detail": detail, "ref": run.ref(fact_key), "keys": set()}
            run.cross_values[reading]["keys"].add(fact_key)
        if reading not in found:
            found.append(reading)
    return found


def _numbers_text(numbers: Sequence[int]) -> str:
    """``第 3–7、9 条``."""

    runs: list[list[int]] = []
    for number in sorted(set(numbers)):
        if runs and number == runs[-1][1] + 1:
            runs[-1][1] = number
        else:
            runs.append([number, number])
    return "第 " + "、".join(f"{low}–{high}" if high > low else str(low) for low, high in runs) + " 条"


def _cross_listing(
    run: _Run, cards: Sequence[dict[str, Any]], first: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The page's ``cross_sheet_values`` and ``gaps``: each reading once, ``applies_to`` naming
    the cards it is for in the summary's numbering (the first card is number ``first``). A value
    the members share (one note for forty marked slabs) gives the ref of its first fact and
    ``fact_count``: every one points at the same statements.

    Not a copy on every card: the fullest real column page (40 instances with geometry, at
    one elevation) has 2.7 KB of the inline budget left; one line on each card takes 3.6 KB."""

    numbers: dict[str, list[int]] = {}
    for position, card in enumerate(cards):
        for reading in card.pop(_CROSS_MARK, ()):
            numbers.setdefault(reading, []).append(first + position)
    values: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    for reading, found in numbers.items():
        if reading in run.cross_values:
            listed = run.cross_values[reading]
            count = len(listed["keys"])
            values.append({
                **listed["detail"], "value_ref": listed["ref"], **({"fact_count": count} if count > 1 else {}),
                "applies_to": _numbers_text(found),
            })
        elif reading in run.cross_gaps:
            gaps.append({**run.cross_gaps[reading], "applies_to": _numbers_text(found)})
    return values, gaps


def _subject_text(kind: str, formal: str, label: str, members: Sequence[str], count: int) -> str:
    """A gap subject in words: ``08/33 柱 KZ-1、KZ-2（共 12 根）``, ``19/33 〈图名〉 的 85 个板区格``."""

    noun, unit = _SUBJECT_NOUNS.get(kind, ("构件", "处"))
    if kind in ("column_instance", "column_schedule_row", "marked_slab") and members:
        shown = list(members[:3])
        text = f"{formal} {noun} {'、'.join(shown)}{'等' if len(members) > len(shown) else ''}"
        return text + (f"（共 {count} {unit}）" if count > len(shown) else "")
    if kind == "slab_panel":
        return f"{formal} {label} 的 {count} 个板区格"
    if kind == "statement":
        return f"{formal} 说明「{_clip(label, 30)}」"
    return f"{formal} {label} {noun}".strip()


def _cross_card(run: _Run, fact: _Fact, ref: str) -> dict[str, Any]:
    """A cross-sheet value expanded by ``fact_refs``: the member it is for, then its entry."""

    subject = fact.value.get("subject") or {}
    return {
        "fact_ref": ref,
        "drawing": subject.get("formal_number") or run.number(fact.drawing_id),
        "subject": cross_value_subject(fact.value, run.number),
        "text": _cross_text(run.number, fact.value),
        **_cross_detail(run.number, fact.value),
    }


def _gap_reason(code: str | None) -> str | None:
    text = str(code or "")
    if text.startswith("target_"):
        return "引用的图无法确定"
    if text.startswith("pointer_target_list:"):
        return "引用的是本套结构图之外的文件"
    return _GAP_REASON_TEXT.get(text)


def _need_text(gap: Any) -> str | None:
    """What exactly the subject lacks, as written: its level, a level name, a scope, a target."""

    need = gap.need
    parts: list[str] = []
    texts = [item.raw for item in (need.level.items if need.level is not None else ()) if item.raw]
    if texts:
        parts.append("标高 " + "、".join(texts[:3]) + ("等" if len(texts) > 3 else ""))
    if need.name:
        parts.append(f"标高名称「{need.name}」")
    if need.scope_texts:
        parts.append("范围 " + "、".join(need.scope_texts[:3]))
    if need.value:
        parts.append(f"写作「{_clip(need.value, 30)}」")
    if need.target:
        parts.append(_NEED_TARGETS.get(need.target) or f"引用「{_clip(need.target, 30)}」")
    return "；".join(parts) or None


def _gap_entry(run: _Run, gap: Any) -> dict[str, Any]:
    """An unresolved gap in ``data.gaps`` (its cards in ``applies_to``): which attribute, what
    the rules found, in words; candidates and outside targets with drawing, text and handles
    (no internal ids)."""

    resolution = gap.resolution
    candidates = resolution.candidates
    reason = None if resolution.reason == "no_statement_in_set" else _gap_reason(resolution.reason)
    return _slim({
        "attribute": _CROSS_PROPERTY_LABELS.get(gap.field, gap.field),
        "need": _need_text(gap),
        "status": resolution.status,
        "status_text": _GAP_STATUS_TEXT.get(resolution.status),
        "reason": reason,
        "candidates": [
            _slim({
                "drawing": item.formal_number or run.number(item.drawing_id),
                "value": item.value,
                "text": _clip(item.text),
                "why": why if (why := _gap_reason(item.reason)) != reason else None,
                "handles": list(item.handles[:CARD_HANDLES_MAX]),
            })
            for item in candidates[:GAP_CANDIDATES_LISTED]
        ],
        "candidates_total": len(candidates) if len(candidates) > GAP_CANDIDATES_LISTED else None,
        "external": [
            _slim({
                "target": item.target,
                "drawing": item.formal_number or run.number(item.drawing_id),
                "text": _clip(item.text),
                "handles": list(item.handles[:CARD_HANDLES_MAX]),
            })
            for item in resolution.external[:GAP_CANDIDATES_LISTED]
        ],
    })


def _cross_page(run: _Run, keys: Iterable[str], data: dict[str, Any], cards: Sequence[dict[str, Any]], first: int) -> str:
    """The cross-sheet part of a page: ``data.cross_sheet_values`` (the values of its cards'
    members), ``data.gaps`` (their unresolved gaps), ``data.counts.gaps`` (gaps by status) and
    the warnings; returns the summary's addition. ``first`` is the number of the first card."""

    values, gaps = _cross_listing(run, cards, first)
    if run.written.cross_paused:
        run.warn(
            "cross_sheet_paused：有图读取失败，跨图取值可能依赖它上面的说法，本次没有做跨图补全；"
            "已写入的跨图取值保持不变、本页不列出，这些图恢复后再查。"
            if run.written.cross_paused == "unreadable" else
            "cross_sheet_paused：跨图补全本次没有完成（内部错误），已写入的跨图取值保持不变、本页不列出；构件本身的读取不受影响。"
        )
        return ""
    cross = run.build.cross
    indices = [
        index for index in dict.fromkeys(index for key in keys for index in cross.items.get(key, ()))
        if _cross_shown(run, index)
    ]
    if not indices:
        return ""
    statuses: dict[str, int] = {}
    for index in indices:
        status = cross.gaps[index].resolution.status
        statuses[status] = statuses.get(status, 0) + 1
    if isinstance(data.get("counts"), dict):
        data["counts"]["gaps"] = statuses
    unresolved = sum(1 for index in indices if index not in cross.fact_of)
    if gaps:
        data["gaps"] = gaps[:GAPS_LISTED]
    if len(gaps) > GAPS_LISTED:
        run.warn(f"gaps_more：本页条目的未解缺口有 {len(gaps)} 种，data.gaps 只列出前 {GAPS_LISTED} 种（各状态数目见 data.counts.gaps）。")
    if values:
        data["cross_sheet_values"] = values

    def labels(status: str) -> str:
        return "、".join(dict.fromkeys(
            _CROSS_PROPERTY_LABELS.get(entry["property"], entry["property"]) for entry in values if entry["status"] == status
        ))

    resolved = sum(1 for entry in values if entry["status"] == "resolved")
    conflicts = sum(1 for entry in values if entry["status"] == "conflict")
    if resolved:
        run.warn(f"contains_cross_sheet_items：data.cross_sheet_values 的{labels('resolved')}是按规则从其他图取的，不是本图写的；回答时写明来源图号。")
    if conflicts:
        run.warn(
            f"contains_conflicts：data.cross_sheet_values 有 {conflicts} 条是多张图说法不一（{labels('conflict')}），"
            "每一句说法、所在图号和句柄都已列出；照实全部报告，不要选边、不要合并，也不要说成图纸没写。"
        )
    parts = [
        *([f"跨图取值 {resolved} 条"] if resolved else []),
        *([f"多图说法冲突 {conflicts} 处"] if conflicts else []),
        *([f"未解缺口 {unresolved} 处（见 data.gaps）"] if unresolved else []),
    ]
    return "、".join(parts)


# --------------------------------------------------------------------------- column cards


def _section_text(section: Mapping[str, Any]) -> str | None:
    if section.get("b") is not None and section.get("h") is not None:
        return f"{_num(section['b'])}x{_num(section['h'])}"
    if section.get("diameter") is not None:
        return f"D{_num(section['diameter'])}"
    return None


def _bar_text(spec: Mapping[str, Any]) -> str | None:
    """A bar text as written, with the count and diameter of each part when it uses a CAD grade code."""

    raw = spec.get("raw")
    if not raw:
        return None
    parts = [part for part in spec.get("parts") or () if part.get("count") and part.get("diameter_mm")]
    if not parts and spec.get("count") and spec.get("diameter_mm"):
        parts = [spec]
    if parts and "%%" in raw:
        read = " + ".join(f"{part['count']} 根 d{_num(part['diameter_mm'])}" for part in parts)
        return f"{raw}（{read}）"
    return raw


def _side_bar_text(bar: Mapping[str, Any]) -> str | None:
    text = _bar_text(bar)
    return f"{bar['position']}:{text}" if text and bar.get("position") else text


def _inline_text(inline: Mapping[str, Any] | None) -> str | None:
    if not inline:
        return None
    parts = [inline["section"]["raw"], inline["longitudinal"]["raw"], inline["stirrup"]["raw"]]
    parts += [f"{bar['position']}:{bar['raw']}" if bar.get("position") else bar["raw"] for bar in inline["side_bars"]]
    return " ".join(part for part in parts if part) or None


def _outline_text(outline: Mapping[str, Any]) -> str | None:
    if outline.get("points"):
        return _points_text(outline["points"])
    box = outline.get("bbox")
    if not box:
        return None
    x0, y0, x1, y1 = box
    if outline.get("radius") is not None:
        return f"circle {_round((x0 + x1) / 2, 1):g},{_round((y0 + y1) / 2, 1):g} r={_round(outline['radius'], 1):g}"
    return _points_text([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


def _schedule_row_text(run: _Run, row: Mapping[str, Any]) -> str:
    number = run.number(row.get("drawing_id")) or str(row.get("drawing_id") or "")
    return f"{number}:{row['detail_handle']}" if row.get("detail_handle") else number


def _column_card(run: _Run, fact: _Fact, ref: str, levels: _LevelAssist | None = None) -> dict[str, Any]:
    value = fact.value
    mark, grid, section, schedule = value["mark"], value["grid"] or {}, value["section_mm"], value["schedule"]
    level, outline = value["elevation_range"], value["outline"]
    scope = run.build.scope(fact.drawing_id)
    unresolved = _unresolved_names(level, scope)
    decided = [str(reason).removeprefix("range_decided_by_") for reason in schedule.get("reasons") or ()
               if str(reason).startswith("range_decided_by_")]
    assisted, ambiguous = _assisted_entries(run, [
        (end, name, pick, _row_fields(run, rows, level, end, scope)) for end, name, pick, rows in levels.column_ends(value)
    ] if levels else [], "column_instance_level", located=True)
    card: dict[str, Any] = {
        "fact_ref": ref,
        "drawing": value["formal_number"] or value["drawing_id"],
        "mark": mark["value"],
        "mark_state": mark["state"],
        "candidates": [item["value"] for item in mark["candidates"]],
        "grid": grid.get("label"),
        "grid_status": None if grid.get("status") in (None, "located") else grid["status"],
        "offset_mm": grid.get("offset_mm"),
        "section_mm": _section_text(section),
        "section_status": None if section["status"] == "measured" else section["status"],
        "elevation": level.get("raw") if level else None,
        "unresolved_levels": "、".join(unresolved) or None,
        "assisted_levels": assisted,
        "assist_ambiguous": ambiguous,
        "schedule": schedule["agreement"],
        "schedule_rows": "、".join(
            f"{run.number(row['drawing_id'])}:{row['detail_handle']}" if row["detail_handle"] else str(run.number(row["drawing_id"]))
            for row in schedule["rows"]
        ) or None,
        "binding_decided_by": "、".join(decided) or None,
        "alias_conflict": [f"平面 {item['plan_mark']} / 柱表 {item['schedule_mark']}" for item in schedule["alias_conflicts"]],
        "inline": _inline_text(value["inline_annotation"]),
        "notes": [note["text"] for note in value["notes"]],
        "flags": value["flags"],
        "run": run.build.run_keys.get(fact.key),
        "confidence": value["confidence_class"],
        "outline_handle": outline["anchor"],
        "mark_handle": (mark["handles"] or [None])[0],
        "bbox": _box(outline["bbox"], 1),
    }
    if run.args.include_geometry:
        card["outline"] = _outline_text(outline)
    return _slim(card)


def _row_card(
    run: _Run, fact: _Fact, ref: str, instances: Mapping[str, int], levels: _LevelAssist | None = None,
) -> dict[str, Any]:
    value = fact.value
    header = value["header_mark"] if value["header_mark_key"] and value["header_mark_key"] != value["mark_key"] else None
    assisted, ambiguous = _assisted_entries(run, [
        (end, name, pick, None) for end, name, pick in levels.row_ends(fact.key, value)
    ] if levels else [], "schedule_row_level")
    return _slim({
        "fact_ref": ref,
        "drawing": value["formal_number"] or value["drawing_id"],
        "mark": value["mark"],
        "header_mark": header,
        "elevation": value["elevation_range"],
        "unresolved_levels": "、".join(_unresolved_names(value["elevation"], run.build.scope(value["drawing_id"]))) or None,
        "assisted_levels": assisted,
        "assist_ambiguous": ambiguous,
        "section_mm": "x".join(_num(item) for item in value["section_mm"]) if value["section_mm"] else None,
        "section": None if value["section_mm"] else value["section"],
        "longitudinal": _bar_text(value["longitudinal"]),
        "stirrup": _bar_text(value["stirrup"]),
        "side_bars": [text for text in (_side_bar_text(bar) for bar in value["side_bars"]) if text],
        "state": None if value["state"] == "parsed" else value["state"],
        "issues": value["issues"],
        "bar_issues": list(dict.fromkeys(
            str(issue) for spec in (value["longitudinal"], value["stirrup"], *value["side_bars"])
            for issue in (spec.get("issues") or ())
        )),
        "detail_check": value["detail_check"]["status"],
        "detail_handle": value["detail_handle"],
        "mark_handle": value["mark_handle"],
        "instances": instances.get(fact.key),
    })


def _type_card(run: _Run, entry: Mapping[str, Any], levels: _LevelAssist | None = None) -> dict[str, Any]:
    sections = list(dict.fromkeys(
        "x".join(_num(item) for item in row["section_mm"]) if row["section_mm"] else (row["section"] or "?")
        for row in entry["rows"]
    ))
    bars = list(dict.fromkeys(row["longitudinal"] for row in entry["rows"] if row["longitudinal"]))
    stirrups = list(dict.fromkeys(row["stirrup"] for row in entry["rows"] if row["stirrup"]))
    assisted, ambiguous = _assisted_entries(run, [
        (end, name, pick, None) for end, name, pick in levels.type_ends(entry)
    ] if levels else [], "column_type_level")
    return _slim({
        "mark": entry["mark"],
        "source": entry["source"],
        "elevation": entry["elevation_range"],
        "unresolved_levels": "、".join(_unresolved_names(entry["elevation"], run.build.scope_of(entry["drawings"]))) or None,
        "assisted_levels": assisted,
        "assist_ambiguous": ambiguous,
        "section_mm": sections[0] if len(sections) == 1 else None,
        "sections": sections if len(sections) > 1 else None,
        "longitudinal": "；".join(bars) or None,
        "stirrup": "；".join(stirrups) or None,
        "header_marks": entry["header_marks"],
        "drawings": _numbers(run, entry["drawings"]),
        "instances": sum(1 for key in entry["instance_keys"] if key in run.written.refs),
        "schedule_rows": [ref for ref in (run.ref(key) for key in entry["row_keys"]) if ref],
        "states": sorted({row["state"] for row in entry["rows"]} - {"parsed"}),
        _CROSS_MARK: _cross_entries(run, [*entry["row_keys"], *entry["instance_keys"]]),
    })


def _coverage_card(run: _Run, fact: _Fact, ref: str) -> dict[str, Any]:
    value = fact.value
    return _slim({
        "fact_ref": ref,
        "drawing": value["formal_number"] or value["drawing_id"],
        "status": value["status"],
        "counts": {key: item for key, item in (value.get("counts") or value.get("totals") or {}).items() if item},
        "marked_slabs": value.get("marked_slabs"),
        "uncovered": value["uncovered"],
    })


def _column_conflict_card(run: _Run, conflict: Mapping[str, Any]) -> dict[str, Any]:
    plan, schedule = conflict["plan"], conflict["schedule"]
    return {
        "kind": conflict["kind"],
        "plan": _slim({
            "mark": plan["mark"],
            "drawings": _numbers(run, plan["drawings"]),
            "instances": len(plan["instances"]),
            "text_handles": plan["text_handles"][:CARD_HANDLES_MAX],
            "text_handles_total": len(plan["text_handles"]) if len(plan["text_handles"]) > CARD_HANDLES_MAX else None,
        }),
        "schedule": _slim({
            "mark": schedule["mark"],
            "header_mark": schedule["header_mark"],
            "drawing": schedule["formal_number"],
            "detail_handle": schedule["detail_handle"],
            "row_ref": run.ref(schedule["row_key"]),
            "row_handles": schedule["row_handles"],
        }),
        "section_match": conflict["section_match"],
    }


def _drawing_text(run: _Run, drawing: str) -> str:
    title = run.build.drawings.get(drawing, {}).get("title")
    return f"{run.number(drawing)}《{title}》" if title else str(run.number(drawing))


def _same_mark_warning(run: _Run, noun: str, texts: Sequence[str], found: int, tail: str = "") -> None:
    more = f"（另有 {found - len(texts)} 个编号同样如此）" if found > len(texts) else ""
    run.warn(
        f"same_mark_separate_definitions：同一{noun}在不同图上有两套及以上定义——{'。'.join(texts)}{more}。"
        f"请按图名分别说明各套，不要合并，也不要只取一套；这不等于图纸冲突{tail}。按来源的对照见 data.same_mark_definitions。"
    )


def _same_mark_brief(run: _Run, noun: str, found: Sequence[Mapping[str, Any]]) -> None:
    """The warning alone, naming each mark's drawings, for a page with no room for the comparison."""

    listed = "、".join(
        f"{item['mark']}（{'、'.join(dict.fromkeys(_numbers(run, [group['drawing_id'] for group in item['groups']])))}）"
        for item in found[:LISTED_PER_WARNING]
    )
    more = f"（另有 {len(found) - LISTED_PER_WARNING} 个编号同样如此）" if len(found) > LISTED_PER_WARNING else ""
    run.warn(
        f"same_mark_separate_definitions：同一{noun}在不同图上有两套及以上定义——{listed}{more}。"
        "这一页放不下按来源的对照，请用 mark 逐个查询；请按图名分别说明各套，不要合并，也不要只取一套；这不等于图纸冲突。"
    )


def _definition_segment(segment: Mapping[str, Any]) -> str:
    """``基础顶面 - (-0.050)：700x700，纵筋 16%%13925（16 根 d25），箍筋 φ10@100``."""

    parts = [str(segment["section"] or "截面未读出")]
    parts += [f"{label} {segment[name]}" for name, label in (("longitudinal", "纵筋"), ("stirrup", "箍筋")) if segment[name]]
    return f"{segment['elevation'] or '（无标高）'}：{'，'.join(parts)}"


def _scoped_same_mark(run: _Run, item: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """A same-mark entry as far as the call's drawings reach: the definitions on them and the
    schedule definitions their columns follow (plans named only among them); None when fewer
    than two definitions remain."""

    if run.scope is None:
        return item
    groups = []
    for group in item["groups"]:
        plans = [plan for plan in group.get("plans") or () if plan in run.scope]
        if group["drawing_id"] in run.scope or plans:
            groups.append({**group, "plans": plans} if "plans" in group else group)
    if len(groups) < 2:
        return None
    kept = {group["drawing_id"] for group in groups}
    differs = item.get("differs")
    if isinstance(differs, Mapping) and "elevations" in differs:
        rows = [row for row in zip(differs["drawings"], differs["elevations"], differs["sections"]) if row[0] in kept]
        differs = {"drawings": [row[0] for row in rows], "elevations": [row[1] for row in rows], "sections": [row[2] for row in rows]}
    return {**item, "groups": groups, "differs": differs}


def _same_marks(run: _Run, keys: Iterable[str]) -> list[Mapping[str, Any]]:
    found = (_scoped_same_mark(run, run.build.same_mark[key]) for key in dict.fromkeys(keys) if key in run.build.same_mark)
    return [item for item in found if item is not None]


def _column_definitions(run: _Run, keys: Iterable[str]) -> list[dict[str, Any]]:
    """``data.same_mark_definitions`` for the page's marks whose sources disagree, with its warning."""

    found = _same_marks(run, keys)
    if found and run.args.definitions_brief:
        _same_mark_brief(run, "编号", found)
        return []
    detailed = run.args.mark_key is not None
    entries, texts = [], []
    for item in found[:LISTED_PER_WARNING]:
        groups, parts = [], []
        for group in item["groups"]:
            plans = _numbers(run, group["plans"])
            segments = group["segments"]
            sections = list(dict.fromkeys(segment["section"] for segment in segments if segment["section"]))
            groups.append(_slim({
                "source": group["source"],
                "drawing": run.number(group["drawing_id"]),
                "title": run.build.drawings.get(group["drawing_id"], {}).get("title"),
                "plans": plans,
                "elevation_range": group["elevation_range"],
                "sections": sections,
                "segments": [_definition_segment(segment) for segment in segments[:DEFINITION_SEGMENTS_LISTED]] if detailed else None,
                "segments_total": len(segments) if detailed and len(segments) > DEFINITION_SEGMENTS_LISTED else None,
                "fact_ref": next((ref for ref in (run.ref(key) for key in group["ref_keys"]) if ref), None),
            }))
            agree = f"，{'、'.join(plans)} 平面上的 {item['mark']} 与它一致" if plans else ""
            parts.append(
                f"{_drawing_text(run, group['drawing_id'])}{_DEFINITION_SOURCE_TEXT[group['source']]}"
                f" 截面 {'、'.join(sections) or '未读出'}{agree}"
            )
        differs = item["differs"]
        entries.append({
            "mark": item["mark"],
            "groups": groups,
            "differs_at": "；".join(
                f"{run.number(drawing)} {elevation or '（无标高）'} 为 {section}"
                for drawing, elevation, section in zip(differs["drawings"], differs["elevations"], differs["sections"])
            ),
        })
        texts.append(f"{item['mark']} 有 {len(groups)} 套：{'；'.join(parts)}")
    if entries:
        _same_mark_warning(run, "编号", texts, len(found))
    return entries


# --------------------------------------------------------------------------- column responses


def _column_mark_match(value: Mapping[str, Any], key: str) -> str | None:
    mark = value["mark"]
    if mark["mark_key"] == key:
        return None
    if any(item["mark_key"] == key for item in mark["candidates"]):
        return "candidate"
    return "no"


def _row_mark_match(value: Mapping[str, Any], key: str) -> str | None:
    if value["mark_key"] == key:
        return None
    if value["header_mark_key"] == key:
        return "header"
    if any(mark_key(item) == key for item in value["mark_candidates"]):
        return "candidate"
    return "no"


def _type_mark_match(entry: Mapping[str, Any], key: str) -> str | None:
    if entry["mark_key"] == key:
        return None
    if any(mark_key(item) == key for item in entry["header_marks"]):
        return "header"
    return "no"


@dataclass
class _Selection:
    """What a query's filters kept.

    ``items`` match, each with how (``mark_match``; ``elevation_match: borrowed`` plus
    ``level_source`` when a number the reader found for a bare level name on the same
    drawing decided it; ``borrowed`` holds those numbers' sources). ``undetermined`` (with
    the bare names) could not be judged against ``elevation_m`` and are listed apart, never
    counted as matches; ``borrowed_no`` were ruled out only by such a borrowed number.
    ``names``: every level name in the scope.
    """

    items: list[tuple[Any, dict[str, Any]]] = field(default_factory=list)
    undetermined: list[tuple[Any, list[str]]] = field(default_factory=list)
    borrowed: list[tuple[Any, list[dict[str, Any]]]] = field(default_factory=list)
    borrowed_no: list[tuple[Any, list[dict[str, Any]]]] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)


def _select(
    run: _Run,
    items: Iterable[Any],
    *,
    on_drawing: Callable[[Any], bool],
    mark_match: Callable[[Any, str], str | None],
    level_of: Callable[[Any], Mapping[str, Any] | None],
    scope_of: Callable[[Any], Mapping[str, Mapping[str, Any]]],
) -> _Selection:
    args = run.args
    found = _Selection()
    for item in items:
        if run.drawing and not on_drawing(item):
            continue
        level = level_of(item)
        for side in ("lower", "upper"):
            name = ((level or {}).get(side) or {}).get("name")
            if level_name_key(name):
                found.names.setdefault(level_name_key(name), str(name))
        notes: dict[str, Any] = {}
        if args.mark_key:
            how = mark_match(item, args.mark_key)
            if how == "no":
                continue
            if how:
                notes["mark_match"] = how
        if args.level_key and args.level_key not in _level_names(level):
            continue
        if args.elevation is not None:
            scope = scope_of(item)
            state, sources = _elevation_state(level, args.elevation, scope)
            if state == "no":
                continue
            if state == "undetermined":
                found.undetermined.append((item, _unresolved_names(level, scope)))
                continue
            if state == "borrowed_no":
                found.borrowed_no.append((item, sources))
                continue
            if state == "borrowed":
                notes["elevation_match"] = "borrowed"
                notes["level_source"] = "；".join(_level_source(run, source) for source in sources)
                found.borrowed.append((item, sources))
        found.items.append((item, notes))
    return found


def _level_source(run: _Run, source: Mapping[str, Any]) -> str:
    """``主屋面=22.5 m（11/33:5C406）``: the value the reader read for a level name, the drawing and the texts it read."""

    handles = [str(handle) for handle in source.get("handles") or ()]
    shown = "、".join(handles[:CARD_HANDLES_MAX]) + (f" 等 {len(handles)} 个" if len(handles) > CARD_HANDLES_MAX else "")
    place = f"{run.number(source.get('drawing_id'))}:{shown}" if shown else run.number(source.get("drawing_id"))
    return f"{source.get('name')}={_num(source.get('value_m'))} m（{place}）"


def _sources_text(run: _Run, groups: Iterable[Sequence[Mapping[str, Any]]]) -> str:
    found: dict[tuple[Any, Any, Any], None] = {}
    for sources in groups:
        for source in sources:
            found.setdefault((source.get("name"), source.get("value_m"), run.number(source.get("drawing_id"))), None)
    return "、".join(f"{name}={_num(value)} m（{drawing}）" for name, value, drawing in found)


def _match_warnings(run: _Run, found: _Selection, noun: str) -> None:
    elevation = _num(run.args.elevation) if run.args.elevation is not None else ""
    if found.borrowed:
        run.warn(
            f"elevation_borrowed：{len(found.borrowed)} {noun}的标高端点只写了名称，是按读图库在同一张图上读到数值的同名标高"
            f"（{_sources_text(run, (sources for _, sources in found.borrowed))}）判断包含 {elevation} m 的；"
            "已标 elevation_match: borrowed，来源图号和句柄见 level_source。"
        )
    if found.borrowed_no:
        run.warn(
            f"elevation_borrowed_excluded：另有 {len(found.borrowed_no)} {noun}按同一张图上读到数值的同名标高"
            f"（{_sources_text(run, (sources for _, sources in found.borrowed_no))}）判断不含 {elevation} m，没有列出。"
        )
    if found.undetermined:
        names = "、".join(dict.fromkeys(name for _, item_names in found.undetermined for name in item_names))
        run.warn(
            f"elevation_undetermined：{len(found.undetermined)} {noun}的标高范围有一端只写了名称（{names or '名称'}），"
            f"规则未能确定名称对应的标高，无法按标高判断是否包含 {elevation} m；它们不算命中，单列在 data.elevation_undetermined。"
        )
    candidates = sum(1 for _, notes in found.items if notes.get("mark_match") == "candidate")
    if candidates:
        run.warn(f"mark_candidate：{candidates} {noun}的编号有歧义，候选里含 {run.args.mark}，已列出并标 mark_match: candidate。")
    headers = sum(1 for _, notes in found.items if notes.get("mark_match") == "header")
    if headers:
        run.warn(f"mark_header：{headers} {noun}是按柱表大样的表头编号 {run.args.mark} 匹配到的，单元格里的编号不同。")
    if run.args.level_key and run.args.level_key not in found.names:
        known = "、".join(found.names[key] for key in sorted(found.names)) or "（无）"
        run.warn(f"level_unknown：本查询范围内没有名为「{run.args.level}」的标高端点；已有的名称：{known}。")


def _undetermined_block(
    run: _Run, found: _Selection, brief: Callable[[Any, list[str]], dict[str, Any]], reason: str,
) -> dict[str, Any] | None:
    if not found.undetermined:
        return None
    total = len(found.undetermined)
    reason = f"{reason}，无法按标高判断是否为 {_num(run.args.elevation)} m"
    if run.args.page > 1:
        return {"total": total, "reason": reason, "listed_on_page": 1}
    block = _slim({
        "total": total,
        "reason": reason,
        "items": [brief(item, names) for item, names in found.undetermined[:UNDETERMINED_LISTED]],
        "not_listed": total - UNDETERMINED_LISTED if total > UNDETERMINED_LISTED else None,
    })
    if total > UNDETERMINED_LISTED:
        _narrow_undetermined(run, found, block)
    return block


def _undetermined_place(item: Any) -> tuple[str | None, str | None]:
    """The drawing and mark of an item not judgeable by elevation (a fact or a column type)."""

    if isinstance(item, _Fact):
        mark = item.value.get("mark")
        if isinstance(mark, Mapping):
            mark = mark.get("value")
        return item.drawing_id, str(mark) if mark else None
    drawings = list(item.get("drawings") or ())
    return (drawings[0] if len(drawings) == 1 else None), item.get("mark")


def _narrow_undetermined(run: _Run, found: _Selection, block: dict[str, Any]) -> None:
    """More items than listed: where they are, and a query that lists fewer of them (one
    drawing, else one mark, else the same scope without ``elevation_m``, paged)."""

    by_drawing: dict[str, int] = {}
    by_mark: dict[str, int] = {}
    for item, _ in found.undetermined:
        drawing, mark = _undetermined_place(item)
        if drawing:
            by_drawing[drawing] = by_drawing.get(drawing, 0) + 1
        if mark:
            by_mark[mark] = by_mark.get(mark, 0) + 1
    query = run.args.query()
    if not run.drawing and by_drawing:
        ordered = sorted(by_drawing.items(), key=lambda entry: run.build.order.get(entry[0], 0))
        block["by_drawing"] = {run.number(drawing): count for drawing, count in ordered}
        top, count = max(ordered, key=lambda entry: entry[1])
        run.hint(run.capability_id, f"只看 {run.number(top)} 上无法按标高判断的 {count} 条", {**query, DRAWING_IDS_FIELD: [run.number(top)]})
        how = f"按 by_drawing 把 {DRAWING_IDS_FIELD} 换成其中一张图再查"
    elif not run.args.mark and by_mark:
        ordered = sorted(by_mark.items(), key=lambda entry: (-entry[1], _mark_order(mark_key(entry[0]))))
        block["by_mark"] = dict(ordered[:UNDETERMINED_LISTED])
        top, count = ordered[0]
        run.hint(run.capability_id, f"只看编号 {top} 无法按标高判断的 {count} 条", {**query, "mark": top})
        how = "按 by_mark 加 mark 缩小范围再查"
        if len(ordered) > UNDETERMINED_LISTED:
            block["marks_not_listed"] = len(ordered) - UNDETERMINED_LISTED
            query.pop("elevation_m", None)
            run.hint(run.capability_id, "去掉 elevation_m 按页查看这个范围的全部条目，逐条核对标高", query)
            how += (
                f"；by_mark 只列出条数最多的 {UNDETERMINED_LISTED} 个编号，另有 {len(ordered) - UNDETERMINED_LISTED} 个编号"
                "的条目请去掉 elevation_m 按页逐条核对"
            )
    else:
        query.pop("elevation_m", None)
        run.hint(run.capability_id, "去掉 elevation_m 按页查看这个范围的全部条目，逐条核对标高", query)
        how = "去掉 elevation_m 按页查看这个范围的全部条目逐条核对"
    run.warn(
        f"elevation_undetermined：无法按标高判断的共 {len(found.undetermined)} 条，data.elevation_undetermined "
        f"只列出前 {UNDETERMINED_LISTED} 条；其余请{how}（见 next_hints）。"
    )


def _column_counts(build: _ColumnBuild, drawing: str | None) -> dict[str, Any]:
    instances = [fact for fact in build.instances if drawing is None or fact.drawing_id == drawing]
    rows = [fact for fact in build.rows if drawing is None or fact.value["drawing_id"] == drawing]
    states = {}
    for fact in instances:
        states[fact.value["mark"]["state"]] = states.get(fact.value["mark"]["state"], 0) + 1
    agreement: dict[str, int] = {}
    for fact in instances:
        agreement[fact.value["schedule"]["agreement"]] = agreement.get(fact.value["schedule"]["agreement"], 0) + 1
    base = sum(
        int(fact.value["counts"].get("base_outlines", 0))
        for key, fact in build.coverage.items() if drawing is None or key == drawing
    )
    return {
        "outlines": len(instances),
        "bound": sum(count for state, count in states.items() if state.startswith("bound")),
        "unlabeled": states.get("unlabeled", 0),
        "ambiguous": states.get("ambiguous", 0),
        "base_outlines": base,
        "schedule_rows": len(rows),
        "agreement": dict(sorted(agreement.items())),
        "named_level_unresolved": sum(
            1 for fact in instances if _unresolved_names(fact.value["elevation_range"], build.scope(fact.drawing_id))
        ) + sum(
            1 for fact in rows if _unresolved_names(fact.value["elevation"], build.scope(fact.value["drawing_id"]))
        ),
    }


def _column_quality(run: _Run, facts: Sequence[_Fact]) -> None:
    """Warnings about what the selected instances could not determine."""

    by_issue: dict[str, list[str]] = {}
    for fact in facts:
        value = fact.value
        number = value["formal_number"] or value["drawing_id"]
        unit = value["unit_factor"] or {}
        if unit.get("status") != "proven":
            by_issue.setdefault("unit", []).append(number)
        grid = value["grid"]
        if grid is None:
            by_issue.setdefault("no_axes", []).append(number)
        elif grid.get("status") == "axes_unlabeled":
            by_issue.setdefault("axes_unlabeled", []).append(number)
    texts = {
        "unit": "unit_unresolved：{0} 的绘图比例未能确认，截面和偏移的毫米值为 null（{1} 根）。",
        "no_axes": "grid_unresolved：{0} 的视图里没有轴网，grid 为 null（{1} 根）。",
        "axes_unlabeled": "grid_unlabeled：{0} 的轴线没有轴号，柱位只有相对轴线的偏移、没有轴号（{1} 根）。",
    }
    for issue, numbers in by_issue.items():
        run.warn(texts[issue].format("、".join(dict.fromkeys(numbers)), len(numbers)))


def _level_hint(run: _Run, unresolved: int, names: Sequence[str], assisted: int = 0) -> None:
    if not unresolved:
        return
    shown = "、".join(names[:3]) + ("等" if len(names) > 3 else "")
    suggest = run.ledger.can_suggest()
    helped = f"其中 {assisted} 条有模型辅助提案给出数值（{ASSISTED_NOTE}，见相应卡片）；" if assisted else ""
    run.warn(
        f"named_level_unresolved：{unresolved} 条的标高端点只写了名称（{shown}），规则未能确定这些名称对应的标高，保持未解；"
        f"{helped}不能据此说图纸没有给出数值{'，可由辅助判读补充（见 next_hints）' if suggest else ''}。"
    )
    if run.ledger.task_off():
        run.warn(TASK_OFF_TEXT[LEVEL_ALIAS_TASK])
    if suggest:
        run.hint(ASSIST_TOOL, "规则未能确定名称标高的数值；可让辅助按图纸说明归并名称标高，之后再查本工具", {"task": LEVEL_ALIAS_TASK})


def _column_elsewhere(run: _Run) -> None:
    """The same mark on drawings the call did not name (instances and table rows), named once."""

    args, build = run.args, run.build
    if not args.mark_key or not run.drawing:
        return
    named = run.scope or frozenset({run.drawing})
    found: dict[str, int] = {}
    for fact in build.instances:
        if fact.drawing_id not in named and _column_mark_match(fact.value, args.mark_key) != "no":
            found[fact.drawing_id] = found.get(fact.drawing_id, 0) + 1
    for fact in build.rows:
        drawing = fact.value["drawing_id"]
        if drawing not in named and _row_mark_match(fact.value, args.mark_key) != "no":
            found[drawing] = found.get(drawing, 0) + 1
    if not found:
        return
    catalog = catalog_with({}, (
        (drawing, str(info.get("number") or ""), str(info.get("title") or "")) for drawing, info in build.drawings.items()
    ))
    text = elsewhere_warning(found, catalog, what=f"编号 {args.mark} 的柱实例或柱表行")
    if text:
        run.warn(text)
        run.hint(run.capability_id, f"编号 {args.mark} 还在这些图上", {
            DRAWING_IDS_FIELD: [run.number(drawing) for drawing in sorted(found, key=lambda key: build.order.get(key, 0))][:DRAWING_IDS_MAX],
            "mark": args.mark,
        })


def _respond_columns(run: _Run, overlay: AssistOverlayReader | None) -> dict[str, Any]:
    build: _ColumnBuild = run.build
    args = run.args
    alias = run.ledger.add(_read_assist(overlay, LEVEL_ALIAS_TASK, {"project_ref": run.project_ref}))
    levels = _LevelAssist(alias.items, build)
    row_instances: dict[str, int] = {}
    for fact in build.instances:
        for key in fact.value["schedule"]["row_keys"]:
            row_instances[key] = row_instances.get(key, 0) + 1

    def card_of(fact: _Fact, ref: str) -> dict[str, Any]:
        if fact.kind == COLUMN_INSTANCE_KIND:
            return _column_card(run, fact, ref, levels)
        if fact.kind == SCHEDULE_ROW_KIND:
            return _row_card(run, fact, ref, row_instances, levels)
        if fact.kind == CROSS_SHEET_VALUE_KIND:
            return _cross_card(run, fact, ref)
        return _coverage_card(run, fact, ref)

    if args.fact_refs:
        return _expand_refs(run, card_of, (
            "ground.column-instance", "ground.schedule-row", "ground.column-extraction-coverage", "ground.cross-sheet-value",
        ))

    drawing, kind = run.drawing, args.result_kind
    scope = _scope_text(run, "全部柱图")
    order = build.order
    if args.level and any(char.isdigit() for char in args.level):
        run.warn(f"level 只按标高名称端点过滤（如 基础顶面、主屋面）；按数值查请用 elevation_m（「{args.level}」按名称比较）。")
    data: dict[str, Any] = {"result_kind": kind, "drawing_id": run.number(drawing)}
    if kind == "instances":
        pool = sorted(build.instances, key=lambda fact: (
            order.get(fact.drawing_id, 0), fact.value["view_key"] != "primary", fact.value["view_key"],
            _mark_order(fact.value["mark"]["mark_key"]), (fact.value["grid"] or {}).get("label") or "",
            _hex_order(fact.value["outline"]["anchor"]),
        ))
        found = _select(run, pool, on_drawing=lambda fact: fact.drawing_id == drawing,
                        mark_match=lambda fact, key: _column_mark_match(fact.value, key),
                        level_of=lambda fact: fact.value["elevation_range"],
                        scope_of=lambda fact: build.scope(fact.drawing_id))
        noun, unit = "柱实例", "根"
    elif kind == "schedule_rows":
        pool = sorted(build.rows, key=lambda fact: (
            order.get(fact.value["drawing_id"], 0), _mark_order(fact.value["mark_key"]),
            _segment_order(fact.value["elevation"]), _hex_order(fact.value["detail_handle"]),
        ))
        found = _select(run, pool, on_drawing=lambda fact: fact.value["drawing_id"] == drawing,
                        mark_match=lambda fact, key: _row_mark_match(fact.value, key),
                        level_of=lambda fact: fact.value["elevation"],
                        scope_of=lambda fact: build.scope(fact.value["drawing_id"]))
        noun, unit = "柱表行", "行"
    else:
        found = _select(
            run, build.types,
            on_drawing=lambda entry: drawing in entry["drawings"] or any(
                build.by_key[key].drawing_id == drawing for key in entry["instance_keys"] if key in build.by_key
            ),
            mark_match=_type_mark_match,
            level_of=lambda entry: entry["elevation"],
            scope_of=lambda entry: build.scope_of(entry["drawings"]),
        )
        noun, unit = "柱类型", "种"
    selected = found.items
    chunk, total, more = _page_items(selected, args)
    cards = []
    for item, notes in chunk:
        card = _type_card(run, item, levels) if kind == "types" else _card(run, card_of, item)
        cards.append({**card, **notes})
    _paging_notes(run, total, len(cards), more)
    _match_warnings(run, found, "条" if kind != "instances" else "根")
    _column_elsewhere(run)
    if kind == "types" and build.unreadable:
        run.warn(
            f"types_partial：柱类型由本次读到的柱表行汇总，{'、'.join(_numbers(run, build.unreadable))} 读取失败，"
            "其上的柱表行不在汇总里；它们在 Ground 里的当前修订仍可用 result_kind=schedule_rows 查到。"
        )
    if kind == "instances":
        _column_quality(run, [item for item, _ in selected])

    def level_and_scope(item: Any) -> tuple[Any, Mapping[str, Any]]:
        if kind == "types":
            return item["elevation"], build.scope_of(item["drawings"])
        if kind == "instances":
            return item.value["elevation_range"], build.scope(item.drawing_id)
        return item.value["elevation"], build.scope(item.value["drawing_id"])

    def brief(item: Any, names: list[str]) -> dict[str, Any]:
        if kind == "types":
            return _slim({"mark": item["mark"], "elevation": item["elevation_range"],
                          "drawings": _numbers(run, item["drawings"]), "unresolved_levels": "、".join(names) or None})
        value = item.value
        level = value["elevation_range"]
        return _slim({
            "fact_ref": run.ref(item.key),
            "drawing": value["formal_number"] or value["drawing_id"],
            "mark": value["mark"]["value"] if kind == "instances" else value["mark"],
            "grid": (value["grid"] or {}).get("label") if kind == "instances" else None,
            "elevation": (level or {}).get("raw") if isinstance(level, Mapping) else level,
            "unresolved_levels": "、".join(names) or None,
            "not_refreshed": _numbers(run, item.stale) if item.stale else None,
        })

    def assisted(item: Any, listed: Sequence[str]) -> bool:
        """Whether a proposal gives one of the item's own unresolved names a value (as its card
        shows them: a column's sources judged together, a row's or a type's by axis range)."""

        if kind == "instances":
            return any(not pick.ambiguous and name in listed for _, name, pick, _ in levels.column_ends(item.value))
        ends = levels.type_ends(item) if kind == "types" else levels.row_ends(item.key, item.value)
        return any(name in listed and (not pick.ambiguous or _by_axes(pick) is not None) for _, name, pick in ends)

    unresolved, names = len(found.undetermined), {name: None for _, listed in found.undetermined for name in listed}
    helped = 0
    for item, _ in selected:
        listed = _unresolved_names(*level_and_scope(item))
        unresolved += bool(listed)
        names.update(dict.fromkeys(listed))
        helped += bool(listed and levels and assisted(item, listed))
    _level_hint(run, unresolved, list(names), helped)
    if args.level_key and args.level_key not in found.names:
        pools = {
            "instances": ("柱实例", build.instances, lambda fact: fact.value["elevation_range"], lambda fact: fact.drawing_id),
            "schedule_rows": ("柱表行", build.rows, lambda fact: fact.value["elevation"], lambda fact: fact.value["drawing_id"]),
        }
        elsewhere = [
            f"{label}（result_kind={name}）" for name, (label, pool, level_of, drawing_of) in pools.items()
            if name != kind and any(
                args.level_key in _level_names(level_of(fact)) and (not drawing or drawing_of(fact) == drawing) for fact in pool
            )
        ]
        if elsewhere:
            run.warn(f"level_elsewhere：「{args.level}」出现在{'、'.join(elsewhere)}的标高端点里。")
    undetermined = _undetermined_block(run, found, brief, "标高端点只写了名称、规则未能确定它对应的标高")
    if undetermined:
        data["elevation_undetermined"] = undetermined

    scoped = [
        conflict for conflict in build.conflicts
        if (not drawing or drawing in conflict["plan"]["drawings"] or drawing == conflict["schedule"]["drawing_id"])
        and (not args.mark_key or args.mark_key in (conflict["plan"]["mark_key"], conflict["schedule"]["mark_key"]))
    ]
    on_page = {
        (item.value["mark"]["mark_key"] if kind == "instances" else item.value["mark_key"]) if kind != "types" else item["mark_key"]
        for item, _ in chunk
    }
    scoped.sort(key=lambda conflict: not ({conflict["plan"]["mark_key"], conflict["schedule"]["mark_key"]} & on_page))
    conflicts = [_column_conflict_card(run, conflict) for conflict in scoped[:CONFLICTS_PER_PAGE]]
    if conflicts:
        run.warn(
            "mark_alias_conflict：" + "；".join(
                f"平面柱号 {item['plan']['mark']} 与柱表 {item['schedule'].get('drawing')} 大样"
                f" {item['schedule'].get('detail_handle')} 的 {item['schedule']['mark']} 不一致"
                for item in conflicts[:3]
            ) + "，两侧都保留在 conflicts 里，未合并。"
        )
    if len(scoped) > len(conflicts):
        run.warn(
            f"conflicts_more：本查询范围内共有 {len(scoped)} 处柱号冲突，conflicts 只列出 {len(conflicts)} 处（涉及本页的在前）；"
            "按 mark 查询可看到某个柱号的冲突。"
        )
    coverage_ids = [drawing] if drawing else list(build.column_sheets)
    counts = {**_column_counts(build, drawing), "matched": total}
    if args.elevation is not None:
        counts["elevation_undetermined"] = len(found.undetermined)
    data.update({
        "counts": counts,
        "conflicts": conflicts,
        "coverage": {
            run.number(key): _slim({
                "status": build.coverage[key].value["status"], "uncovered": build.coverage[key].value["uncovered"],
                "not_refreshed": _numbers(run, build.coverage[key].stale) if build.coverage[key].stale else None,
            })
            for key in coverage_ids if key in build.coverage
        },
        "drawings": _drawings_block(run, [
            *(drawing_id for item, _ in chunk for drawing_id in (item["drawings"] if kind == "types" else [item.drawing_id])),
        ]),
    })

    if not cards:
        return _column_empty(run, data, kind, noun, scope, total, found)
    shown_from = (args.page - 1) * args.limit + 1
    extra = ""
    if kind == "instances":
        agreement = [item.value["schedule"]["agreement"] for item, _ in selected]
        extra = f"柱表一致 {agreement.count('agree')}、别名冲突 {agreement.count('mark_alias_conflict')}；"
    if found.undetermined:
        extra += f"另有 {len(found.undetermined)} 条无法按标高判断（见 data.elevation_undetermined）；"
    keys = [key for item, _ in chunk for key in ((*item["row_keys"], *item["instance_keys"]) if kind == "types" else (item.key,))]
    cross = _cross_page(run, keys, data, cards, shown_from)
    if cross:
        extra += f"{cross}；"
    marks = [
        item["mark_key"] if kind == "types" else item.value["mark"]["mark_key"] if kind == "instances" else item.value["mark_key"]
        for item, _ in chunk
    ]
    definitions = _column_definitions(run, [*marks, *([args.mark_key] if args.mark_key else [])])
    if definitions:
        data["same_mark_definitions"] = definitions
    summary = (
        f"{noun} {total} {unit}（{scope}），本页第 {shown_from}–{shown_from + len(cards) - 1} 条；{extra}"
        f"Ground 新写 {run.written.written}、复用 {run.written.reused}。"
    )
    return _finish(run, summary, data, cards, total=total, more=more)


def _unreadable_in_scope(run: _Run) -> list[str]:
    """Unreadable sheets the query's answer may depend on: all of them for a project-wide query,
    else the drawing itself, the sheets its coverage fact depends on and those any fact on it
    was not refreshed or not written for."""

    unreadable = run.build.unreadable
    if not unreadable:
        return []
    if not run.drawing:
        return sorted(unreadable, key=lambda drawing: run.build.order.get(drawing, 0))
    related = {run.drawing}
    coverage = run.build.coverage.get(run.drawing)
    if coverage is not None:
        related |= _fact_drawings(coverage.kind, coverage.value, coverage.drawing_id) | set(coverage.stale)
    for fact in (*run.written.held.values(), *run.written.kept, *run.written.unwritten):
        if not fact.stale_reason and _on_sheet(fact, run.drawing):
            related |= set(fact.stale)
    return sorted(set(unreadable) & related, key=lambda drawing: run.build.order.get(drawing, 0))


def _empty_unsure(
    run: _Run, data: dict[str, Any], noun: str, scope: str, found: _Selection | None, undetermined: int = 0,
) -> dict[str, Any] | None:
    """The empty answer when "none" cannot be claimed: items not judgeable by elevation, or
    unreadable sheets the answer may depend on (facts not written because of them included)."""

    undetermined = len(found.undetermined) if found is not None else undetermined
    missing = _unreadable_in_scope(run)
    if not undetermined and not missing:
        return None
    parts = []
    if undetermined:
        parts.append(f"{undetermined} 条无法按标高判断（见 data.elevation_undetermined）")
    if missing:
        reasons = "、".join(
            f"{run.number(item)}（{_UNREADABLE_TEXT.get(run.build.unreadable[item], run.build.unreadable[item])}）" for item in missing
        )
        parts.append(f"{reasons} 读取失败，上面的内容本次无法确认")
    hidden = _unwritten_in_scope(run)
    if hidden:
        parts.append(f"{_hidden_text(run, hidden)}，本次不写入、不列出")
    elevation = f"能确定为 {_num(run.args.elevation)} m 的" if undetermined else "符合条件的"
    return _finish(
        run, f"{scope} 上没有{elevation}{noun}，但不能断定没有：{'；'.join(parts)}。", data, [], total=0, more=False,
        reason="elevation_undetermined" if undetermined else "sheet_unreadable",
        recovery=("无法判断的条目列在 data.elevation_undetermined，可按其 fact_ref 展开后逐条核对标高。" if undetermined
                  else "这些图的编译产物损坏或缺失；重新编译后再查。"),
    )


def _column_empty(
    run: _Run, data: dict[str, Any], kind: str, noun: str, scope: str, total: int, found: _Selection | None = None,
) -> dict[str, Any]:
    build: _ColumnBuild = run.build
    drawing = run.drawing
    plans = "、".join(_numbers(run, build.plan_sheets))
    schedules = "、".join(_numbers(run, build.schedule_sheets))
    if total:
        return _finish(run, f"{noun}共 {total} 条，第 {run.args.page} 页没有内容。", data, [], total=total, more=False,
                       reason="page_out_of_range", recovery="把 page 改回有效范围。")
    unsure = _empty_unsure(run, data, noun, scope, found)
    if unsure is not None:
        return unsure
    if drawing and kind == "instances" and drawing not in build.plan_sheets:
        coverage = build.coverage.get(drawing)
        base = int(coverage.value["counts"].get("base_outlines", 0)) if coverage else 0
        detail = f"只有 {base} 个无编号的柱底轮廓，" if base else ""
        if drawing in build.schedule_sheets:
            detail += "是柱表图，"
        if plans:
            run.hint(run.capability_id, f"柱平面图是 {plans}", {DRAWING_IDS_FIELD: [run.number(build.plan_sheets[0])]})
        if drawing in build.schedule_sheets:
            run.hint(run.capability_id, "该图的柱表行", {DRAWING_IDS_FIELD: [run.number(drawing)], "result_kind": "schedule_rows"})
        return _finish(run, f"{scope} 上没有带柱号的柱实例。", data, [], total=0, more=False,
                       reason="no_column_marks_on_sheet",
                       recovery=f"{scope} {detail}没有可读的柱号；柱实例请查柱平面图 {plans or '（本项目没有）'}。")
    if drawing and kind == "schedule_rows" and drawing not in build.schedule_sheets:
        if schedules:
            run.hint(run.capability_id, f"柱表图是 {schedules}", {DRAWING_IDS_FIELD: [run.number(build.schedule_sheets[0])], "result_kind": "schedule_rows"})
        inline = any(fact.value["inline_annotation"] for fact in build.instances if fact.drawing_id == drawing)
        note = "该图的截面和配筋是平面原位标注，见 instances 的 inline 字段；" if inline else ""
        if "wall_column_schedule" in build.view_types.get(drawing, ()):
            note += "该图上的表是墙柱表（wall_column_schedule），本工具不读墙柱，表格单元只在覆盖记录里计数；"
        return _finish(run, f"{scope} 上没有柱表行。", data, [], total=0, more=False,
                       reason="no_schedule_rows_on_sheet", recovery=f"{note}柱表行请查 {schedules or '（本项目没有柱表图）'}。")
    if not run.args.filtered() or (drawing and not (run.args.mark or run.args.elevation is not None or run.args.level)):
        return _finish(run, f"{scope} 上没有{noun}。", data, [], total=0, more=False,
                       reason="no_column_marks_on_sheet" if kind == "instances" else "nothing_read",
                       recovery=f"柱平面图是 {plans or '（无）'}，柱表图是 {schedules or '（无）'}。")
    return _finish(run, f"{scope} 上没有符合条件的{noun}。", data, [], total=0, more=False,
                   reason="no_match", recovery="放宽 mark、elevation_m 或 level 条件再查。")


# --------------------------------------------------------------------------- slab cards


def _quantity(item: Mapping[str, Any] | None) -> Any:
    """A read value: the number, or ``[low, high]`` when the source gives a range."""

    if not item:
        return None
    value, low, high = item.get("value"), item.get("low"), item.get("high")
    if low is not None and high is not None and low != high:
        return [low, high]
    return value if value is not None else low


def _unit_text(unit: Mapping[str, Any] | None) -> str | None:
    if not unit:
        return None
    if unit.get("status") == "proven" and unit.get("mm_per_unit"):
        scale = f"（{unit['scale_text']}）" if unit.get("scale_text") else ""
        return f"{_num(unit['mm_per_unit'])} mm/单位{scale}"
    reasons = "、".join(unit.get("reasons") or ())
    return f"{unit.get('status')}：{reasons}" if reasons else str(unit.get("status"))


def _bay_text(bay: Mapping[str, Any] | None) -> str | None:
    if not bay:
        return None

    def span(pair: Sequence[Any]) -> str:
        ends = [*pair, None, None][:2]
        return f"{ends[0] or '外'}~{ends[1] or '外'}"

    return f"{span(list(bay.get('x') or ()))}/{span(list(bay.get('y') or ()))}"


def _extent_text(extent: Mapping[str, Any] | None) -> str | None:
    if not extent or not (extent.get("x") or extent.get("y")):
        return None
    x, y = extent.get("x"), extent.get("y")
    return f"{'~'.join(x) if x else '?'}/{'~'.join(y) if y else '?'}"


def _rebar_text(items: Iterable[Mapping[str, Any]]) -> str | None:
    by_direction: dict[str, list[str]] = {}
    for item in items:
        raws = by_direction.setdefault(item.get("direction") or "?", [])
        if item.get("raw") and item["raw"] not in raws:
            raws.append(item["raw"])
    return "；".join(f"{direction}: {'、'.join(raws)}" for direction, raws in by_direction.items() if raws) or None


def _exception_card(item: Mapping[str, Any]) -> dict[str, Any]:
    axis = item.get("axis_range") or {}
    return _slim({
        "quantity": item["quantity"],
        "value": _quantity(item),
        "scope": "、".join(item["scope_texts"]) or item["scope_text"],
        "scope_kind": item["scope_kind"],
        "axes": "~".join(axis.get("labels") or ()) or None,
        "binding": item["binding"],
        "applies": None if item["applies"] is True else item["applies"],
        "text": item["raw"],
    })


def _field_card(run: _Run, fact: _Fact, ref: str, clauses: Mapping[str, _Assist]) -> dict[str, Any]:
    value = fact.value
    thickness, top = value["default_thickness_mm"] or {}, value["default_top_elevation_m"] or {}
    panels = value["panel_status"] == "panels"
    card: dict[str, Any] = {
        "fact_ref": ref,
        "drawing": value["formal_number"] or value["drawing_id"],
        "view": None if value["view_key"] == "primary" else value["view_key"],
        "title": (value["title"] or {}).get("text"),
        "status": value["status"],
        "default_thickness_mm": _quantity(thickness),
        "thickness_text": thickness.get("raw"),
        "default_top_elevation_m": _quantity(top),
        "elevation_kind": top.get("elevation_kind"),
        "top_elevation_text": top.get("raw"),
        "exceptions": [_exception_card(item) for item in value["exceptions"]],
        "unparsed_clauses": [item["text"] for item in value["unparsed_clauses"]],
        "statements": [f"{item['kind']}：{item['raw']}" for item in value["statements"]],
        "missing": [f"{item['quantity']}：{item['reason']}" for item in value["missing"]],
        "conflicts": [
            {"quantity": item["quantity"], "values": [f"{_num(_quantity(entry))}（{entry['raw']}）" for entry in item["values"] if entry]}
            for item in value["conflicts"]
        ],
        "title_agreement": None if value["title_agreement"] in (None, "agree") else value["title_agreement"],
        "panel_status": None if panels else value["panel_status"],
        "panel_reasons": None if panels else value["panel_reasons"],
        "panel_counts": value["panel_counts"],
        "unit": _unit_text(value["unit_factor"]),
        "note_handle": value["source"]["handle"],
        "confidence": value["confidence_class"],
    }
    assisted = clauses.get(fact.drawing_id)
    if assisted is not None and assisted.items:
        found = []
        for item in assisted.items:
            if item.get("view_key") and item["view_key"] != value["view_key"]:
                continue
            if item.get("drawing_id") and str(item["drawing_id"]) not in (fact.drawing_id, value["formal_number"]):
                continue
            found.append(_slim({
                "quantity": item.get("quantity"),
                "value": item.get("value", item.get("value_text")),
                "scope_kind": item.get("scope_kind"),
                "scope": "、".join(str(text) for text in item.get("scope_texts") or ()) or None,
                "clause": item.get("clause_text"),
                "handles": [str(handle) for handle in item.get("handles") or ()],
                "provenance": "llm_assisted",
                "assist_ref": str(item["assist_ref"]),
            }))
            run.ledger.use("slab_note_exception", str(item["assist_ref"]))
        card["assisted_exceptions"] = found
    return _slim(card)


def _panel_card(run: _Run, fact: _Fact, ref: str) -> dict[str, Any]:
    value = fact.value
    geometry, classification = value["geometry"], value["classification"]
    thickness, top = value["thickness_mm"], value["top_elevation_m"]
    rebar = value["rebar"] or {}
    card: dict[str, Any] = {
        "fact_ref": ref,
        "drawing": value["formal_number"] or value["drawing_id"],
        "view": None if value["view_key"] == "primary" else value["view_key"],
        "bay": _bay_text(value["grid_bay"]),
        "classification": classification["value"],
        "cues": "+".join(classification["cues"]) or None,
        "void_reasons": "+".join(classification["void_reasons"]) or None,
        "reason": classification["reason"],
        "thickness_mm": _quantity(thickness),
        "thickness_basis": None if thickness["basis"] == PANEL_CARD_DEFAULTS["thickness_basis"] else thickness["basis"],
        "top_elevation_m": _quantity(top),
        "top_basis": None if top["basis"] == PANEL_CARD_DEFAULTS["top_basis"] else top["basis"],
        "pending": "；".join(dict.fromkeys(
            item["note"] or item["raw"] for item in (*thickness["pending_exceptions"], *top["pending_exceptions"])
        )) or None,
        "candidates": [f"{_num(item['value'])}（{item['basis']}）" for item in (*thickness["candidates"], *top["candidates"])],
        "size_mm": "x".join(_num(item) for item in geometry["size_mm"]) if geometry["size_mm"] else None,
        "area_m2": geometry["area_m2"],
        "shape": None if geometry["is_rect"] else "polygon",
        "bottom_rebar": _rebar_text(rebar.get("bottom") or ()),
        "top_rebar": _rebar_text(rebar.get("top") or ()),
        "rebar_ambiguous": len(rebar.get("ambiguous") or ()) or None,
        "texts": [item["raw"] for item in value["local_texts"]],
        "confidence": value["confidence_class"],
        "bbox": _box(geometry["bbox"], 1),
    }
    if run.args.include_geometry:
        card["outline"] = _points_text(geometry["outline"])
        card["holes"] = [_points_text(ring) for ring in geometry["holes"]]
    return _slim(card)


_MARKED_DERIVATIONS = {"derived_bottom_plus_thickness": "由板底标高和板厚推算"}


def _source_text(run: _Run, item: Mapping[str, Any], own: str | None = None) -> str:
    """The text a value was read from; the drawing number only when it is not the card's own drawing."""

    raw = " ".join(str(item.get("raw") or "").split())
    if len(raw) > SOURCE_TEXT_MAX:
        raw = raw[: SOURCE_TEXT_MAX - 1] + "…"
    drawing = item.get("drawing_id")
    return f"{run.number(drawing)} {raw}" if drawing and drawing != own else raw


def _handles_text(handles: Sequence[str]) -> str | None:
    shown = "、".join(handles[:CARD_HANDLES_MAX])
    return f"{shown} 等 {len(handles)} 个" if len(handles) > CARD_HANDLES_MAX else shown or None


def _marked_evidence(run: _Run, value: Mapping[str, Any]) -> list[str]:
    """One line per read quantity (where it was read, how many other places agree, both sides of a
    conflict, how it was derived) and one line naming everything that was not read."""

    lines, missing = [], []
    own = value["drawing_id"]
    for name, _ in _MARKED_QUANTITIES:
        quantity, label = value[name], _QUANTITY_LABELS[name]
        status = quantity["status"]
        if status == "missing":
            missing.append(label if quantity["reason"] in (None, "not_stated") else f"{label}（{quantity['reason']}）")
        elif status == "conflict":
            lines.append(f"{label} 冲突：" + "／".join(
                f"{_num(item['value'])}（{_source_text(run, item, own)}）" for item in quantity["conflicts"]
            ))
        elif status == "derived":
            lines.append(f"{label} {_num(quantity['value'])}：{_MARKED_DERIVATIONS.get(quantity['basis'], quantity['basis'])}")
        else:
            line = f"{label} {_num(quantity['value'])}：{_source_text(run, quantity, own)}"
            others = list(dict.fromkeys(_numbers(run, (item["drawing_id"] for item in quantity["corroboration"] if item["drawing_id"]))))
            if quantity["corroboration"]:
                line += f"（另 {len(quantity['corroboration'])} 处一致{'：' + '、'.join(others) if others else ''}）"
            lines.append(line)
    if missing:
        lines.append("未读到：" + "、".join(missing))
    return lines


def _rebar_roles_text(roles: Sequence[Mapping[str, Any]]) -> list[str]:
    """``板底附加筋 %%13220@100 X 向 ×8：4-2000~4+2000、…``: label (or 未标角色), spec and
    direction as drawn, with each bar's ends as axis±mm."""

    groups: dict[tuple[str, str, str], list[str]] = {}
    for item in roles:
        key = (item["label"] or "未标角色", item["raw"], f"{item['direction']} 向" if item["direction"] else "方向未定")
        groups.setdefault(key, []).append(_ends_text(item["ends"]))
    return [
        f"{label} {spec} {direction} ×{len(ends)}：{'、'.join(dict.fromkeys(end for end in ends if end)) or '范围未定'}"
        for (label, spec, direction), ends in groups.items()
    ]


def _ends_text(ends: Sequence[Mapping[str, Any]] | None) -> str | None:
    if not ends or any(end["axis"] is None for end in ends):
        return None
    return "~".join(end["axis"] + _offset_text(end["offset_mm"]) for end in ends)


def _offset_text(offset: float | None) -> str:
    return "" if offset is None or abs(offset) < 0.5 else f"{offset:+.0f}"


def _features_text(run: _Run, features: Sequence[Mapping[str, Any]]) -> list[str]:
    """Beams one by one (axis and range); pits and strips grouped by label, with their bays.
    Only what is labelled inside the outline: no strip label, no strip line."""

    lines: list[str] = []
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for item in features:
        if item["kind"] != "foundation_beam":
            groups.setdefault((item["raw"], item["drawing_id"]), []).append(item)
            continue
        where = f"{item['axis']} 轴" if item["axis"] else "不在标注轴线上"
        if item["axis_range"] and all(item["axis_range"]):
            where += f" {item['axis_range'][0]}~{item['axis_range'][1]}"
        lines.append(f"基础梁 {item['raw']}：{where}（{run.number(item['drawing_id'])} {item['handle']}）")
    for (raw, drawing), items in groups.items():
        bays = "、".join(dict.fromkeys(_feature_bay_text(item["bay"]) for item in items))
        lines.append(f"{raw} ×{len(items)}：{bays}（{run.number(drawing)}）")
    return lines


def _feature_bay_text(bay: Mapping[str, Sequence[str | None]]) -> str:
    return "/".join("~".join(label or "?" for label in bay[axis]) for axis in ("x", "y"))


def _slab_card(run: _Run, fact: _Fact, ref: str) -> dict[str, Any]:
    value = fact.value
    grid = _extent_text(value["grid"])
    occurrences = []
    for item in value["occurrences"]:
        text = f"{run.number(item['drawing_id'])} {item['matched_by']}：{_handles_text(item['outline_handles']) or '无轮廓'}"
        if _extent_text(item["grid"]) not in (None, grid):
            text += f"；轴 {_extent_text(item['grid'])}"
        if run.args.include_geometry and item["outline"]:
            text += f"；轮廓 {_points_text(item['outline'])}"
        occurrences.append(text)
    card: dict[str, Any] = {
        "fact_ref": ref,
        "mark": value["mark"],
        "slab_kind": value["slab_kind"],
        "drawing": value["formal_number"] or value["drawing_id"],
        **{name: value[name]["value"] if value[name]["status"] not in ("conflict", "missing") else None for name, _ in _MARKED_QUANTITIES},
        "evidence": _marked_evidence(run, value),
        "size_mm": "x".join(_num(item) for item in value["size_mm"]) if value["size_mm"] else None,
        "grid": grid,
        "occurrences": occurrences,
        "also_marked_on": _numbers(run, value.get("also_marked_on") or ()),
        "rebar": "、".join(dict.fromkeys(item["raw"] for item in value["rebar_texts"] if item["raw"])) or None,
        "rebar_roles": _rebar_roles_text(value.get("rebar_roles") or []) or None,
        "features": _features_text(run, value.get("features") or []) or None,
        "outline_status": None if value["outline_status"] == "outline_found" else value["outline_status"],
        "warnings": value["warnings"],
        "confidence": value["confidence_class"],
        "mark_handle": value["mark_handle"],
    }
    return _slim(card)


def _conflict_subject(run: _Run, conflict: Mapping[str, Any]) -> str:
    quantity = _QUANTITY_LABELS.get(conflict["quantity"], conflict["quantity"])
    if conflict.get("mark"):
        return f"板号 {conflict['mark']} 的{quantity}"
    where = "、".join(_numbers(run, conflict["drawings"]))
    noun = "区格" if conflict["kind"] == "panel_value_conflict" else "板说明"
    return f"{where} {noun}的{quantity}"


def _listed(items: Sequence[str], separator: str = "；") -> str:
    shown = separator.join(items[:LISTED_PER_WARNING])
    return f"{shown} 等 {len(items)} 处" if len(items) > LISTED_PER_WARNING else shown


def _slab_conflict_card(run: _Run, conflict: Mapping[str, Any]) -> dict[str, Any]:
    return _slim({
        "kind": conflict["kind"],
        "subject_ref": run.ref(conflict["subject_key"]),
        "mark": conflict.get("mark"),
        "quantity": conflict["quantity"],
        "drawings": _numbers(run, conflict["drawings"]),
        "values": conflict["values"],
    })


def _slab_definitions(run: _Run, keys: Iterable[str]) -> list[dict[str, Any]]:
    """``data.same_mark_definitions`` for the page's marked slabs read with different values on
    unlinked drawings, with its warning (the card keeps its own drawing's values)."""

    found = _same_marks(run, keys)
    if found and run.args.definitions_brief:
        _same_mark_brief(run, "板号", found)
        return []
    entries, texts, shown_on = [], [], []
    for item in found[:LISTED_PER_WARNING]:
        groups, parts = [], []
        for group in item["groups"]:
            values = {name: group["values"][name] for name, _ in _MARKED_QUANTITIES if name in group["values"]}
            groups.append(_slim({
                "drawing": run.number(group["drawing_id"]),
                "title": run.build.drawings.get(group["drawing_id"], {}).get("title"),
                **values,
                "mark_handle": group["mark_handle"],
                "fact_ref": run.ref(group["ref_key"]),
            }))
            stated = "、".join(f"{_QUANTITY_LABELS[name]} {_num(value)}" for name, value in values.items())
            parts.append(f"{_drawing_text(run, group['drawing_id'])} {stated or '未读出取值'}")
        fact = run.build.by_key.get(item["groups"][0]["ref_key"])
        if fact is not None:
            shown_on.append(f"{item['mark']} 的卡片按 {run.number(fact.drawing_id)}")
        entries.append({"mark": item["mark"], "groups": groups})
        texts.append(f"{item['mark']} 有 {len(groups)} 套：{'；'.join(parts)}")
    if entries:
        tail = f"；{'、'.join(shown_on)} 那一套给值，其余图只记在 also_marked_on" if shown_on else ""
        _same_mark_warning(run, "板号", texts, len(found), tail)
    return entries


# --------------------------------------------------------------------------- slab responses


def _within(quantity: Mapping[str, Any] | None, elevation: float) -> str:
    if not quantity:
        return "undetermined"
    value, low, high = quantity.get("value"), quantity.get("low"), quantity.get("high")
    low = low if low is not None else value
    high = high if high is not None else value
    if low is None or high is None:
        return "undetermined"
    low, high = min(low, high), max(low, high)
    return "yes" if low - ELEVATION_TOLERANCE_M <= elevation <= high + ELEVATION_TOLERANCE_M else "no"


def _field_elevation(value: Mapping[str, Any], elevation: float) -> str | None:
    if _within(value["default_top_elevation_m"], elevation) == "yes":
        return None
    if any(item["quantity"] == "top_elevation_m" and _within(item, elevation) == "yes" for item in value["exceptions"]):
        return "exception"
    return "undetermined" if _within(value["default_top_elevation_m"], elevation) == "undetermined" else "no"


def _clause_elevation(raw: Any) -> float | None:
    """The one absolute structural elevation a clause states, or None when its text does not
    give exactly one with certainty: none, several or a range, a relative one (``H-0.050``,
    ``比楼面低0.050``), an architectural one, or one written with full-width digits or signs."""

    text = str(raw or "")
    numbers = _CLAUSE_ELEVATION.findall(text)
    if len(numbers) != 1 or _CLAUSE_UNCERTAIN.search(text):
        return None
    return float(numbers[0])


def _pending_match(quantity: Mapping[str, Any], elevation: float) -> bool:
    """Whether an exception clause not located on the sheet may set this top elevation: one
    stating a single absolute elevation equal to ``elevation``, or any whose elevation cannot be
    read with certainty (``_clause_elevation``). A clause the reader found not to be a
    structural slab-top elevation (``not_structural_elevation``) never counts."""

    for item in quantity.get("pending_exceptions") or ():
        if item.get("reason") == "not_structural_elevation":
            continue
        stated = _clause_elevation(item.get("raw"))
        if stated is None or abs(stated - elevation) <= ELEVATION_TOLERANCE_M:
            return True
    return False


def _panel_elevation(value: Mapping[str, Any], elevation: float) -> str | None:
    top = value["top_elevation_m"]
    if top["basis"] == "not_applicable":
        return "no"
    state = _within(top, elevation)
    if state == "yes":
        return None
    if _pending_match(top, elevation):
        return "pending_exception"
    if state == "undetermined":
        return "undetermined"
    if any(_within({"value": item["value"]}, elevation) == "yes" for item in top["candidates"]):
        return "candidate"
    return "no"


def _instance_elevation(value: Mapping[str, Any], elevation: float) -> str | None:
    state = _within(value["top_elevation_m"], elevation)
    if state == "yes":
        return None
    if state == "undetermined":
        return "undetermined"
    if any(_within(item, elevation) == "yes" for item in value["top_elevation_m"]["conflicts"]):
        return "conflict_side"
    return "no"


def _on_sheet(fact: _Fact, drawing: str) -> bool:
    if fact.drawing_id == drawing:
        return True
    return fact.kind == SLAB_INSTANCE_KIND and any(item["drawing_id"] == drawing for item in fact.value["occurrences"])


def _slab_counts(build: _SlabBuild, drawing: str | None) -> dict[str, Any]:
    fields = [fact for fact in build.fields if drawing is None or fact.drawing_id == drawing]
    panels = [fact for fact in build.panels if drawing is None or fact.drawing_id == drawing]
    instances = [fact for fact in build.instances if drawing is None or _on_sheet(fact, drawing)]
    classes = {name: 0 for name in SLAB_CLASSIFICATIONS}
    pending = 0
    for fact in panels:
        classes[fact.value["classification"]["value"]] = classes.get(fact.value["classification"]["value"], 0) + 1
        pending += int(bool(fact.value["thickness_mm"]["pending_exceptions"] or fact.value["top_elevation_m"]["pending_exceptions"]))
    return {
        "fields": len(fields),
        "panels": classes,
        "instances": len(instances),
        "exceptions": sum(len(fact.value["exceptions"]) for fact in fields),
        "unparsed_clauses": sum(len(fact.value["unparsed_clauses"]) for fact in fields),
        "panels_with_pending_exceptions": pending,
        "value_conflicts": sum(len(fact.value["conflicts"]) for fact in instances),
    }


def _slab_quality(run: _Run, fields: Sequence[_Fact], chunk: Sequence[_Fact]) -> None:
    ungridded, unproven, unparsed = [], [], []
    for fact in fields:
        value = fact.value
        label = (value["formal_number"] or value["drawing_id"]) + ("" if value["view_key"] == "primary" else f" 的「{value['view_key']}」")
        if value["panel_status"] != "panels":
            ungridded.append(f"{label}（{'、'.join(value['panel_reasons']) or value['panel_status']}）")
        if (value["unit_factor"] or {}).get("status") != "proven":
            unproven.append(label)
        if value["unparsed_clauses"]:
            unparsed.append(f"{label} {len(value['unparsed_clauses'])} 条")
    if ungridded:
        run.warn(f"subview_grid_unresolved：{_listed(ungridded, '、')} 未能划分板区格，区格计数为 null，只给说明。")
    if unproven:
        run.warn(f"unit_unresolved：{_listed(unproven, '、')} 的绘图比例未能确认，毫米尺寸为 null。")
    if unparsed:
        run.warn(f"unparsed_clause：{_listed(unparsed, '、')}板说明未能解析，原文见 unparsed_clauses，没有据此改值。")
    pending = [fact for fact in chunk if fact.kind == SLAB_PANEL_KIND and (
        fact.value["thickness_mm"]["pending_exceptions"] or fact.value["top_elevation_m"]["pending_exceptions"]
    )]
    if pending:
        run.warn(f"pending_exception：本页 {len(pending)} 个区格有没在图上定位的例外条款，数值仍按默认，条款见 pending。")
    unresolved = [fact for fact in chunk if fact.kind == SLAB_PANEL_KIND and fact.value["classification"]["value"] == "unresolved"]
    if unresolved:
        run.warn(f"unresolved_panel：本页 {len(unresolved)} 个区格判断不了是板还是洞口，原因见 reason。")
    doubled = [fact for fact in chunk if fact.kind == SLAB_INSTANCE_KIND and fact.value.get("also_marked_on")]
    if doubled:
        run.warn("mark_repeated：" + _listed([
            f"板号 {fact.value['mark']} 在 {'、'.join(_numbers(run, fact.value['also_marked_on']))}" for fact in doubled
        ]) + " 也有编号文字，按首次出现合并。")


def _respond_slabs(run: _Run, overlay: AssistOverlayReader | None) -> dict[str, Any]:
    build: _SlabBuild = run.build
    args = run.args
    clauses: dict[str, _Assist] = {}

    def card_of(fact: _Fact, ref: str) -> dict[str, Any]:
        if fact.kind == SLAB_FIELD_KIND:
            if overlay is not None and fact.drawing_id not in clauses:
                clauses[fact.drawing_id] = run.ledger.add(_read_assist(overlay, SLAB_NOTE_CLAUSE_TASK, {
                    "project_ref": run.project_ref, "drawing_id": fact.drawing_id, "formal_number": run.number(fact.drawing_id),
                }))
            return _field_card(run, fact, ref, clauses)
        if fact.kind == SLAB_PANEL_KIND:
            return _panel_card(run, fact, ref)
        if fact.kind == SLAB_INSTANCE_KIND:
            return _slab_card(run, fact, ref)
        if fact.kind == CROSS_SHEET_VALUE_KIND:
            return _cross_card(run, fact, ref)
        return _coverage_card(run, fact, ref)

    if args.fact_refs:
        return _expand_refs(run, card_of, (
            "ground.slab-field", "ground.slab-panel", "ground.slab-instance", "ground.slab-extraction-coverage",
            "ground.cross-sheet-value",
        ))
    drawing, kind = run.drawing, args.result_kind
    scope = _scope_text(run, "全部板图")
    if args.mark and kind != "instances":
        run.warn("mark 只用于 result_kind = instances（有编号的板），本次已忽略。")
    if args.classification and kind != "panels":
        run.warn("classification 只用于 result_kind = panels，本次已忽略。")
    order = build.order
    if kind == "fields":
        pool = sorted(build.fields, key=lambda fact: (order.get(fact.drawing_id, 0), fact.value["view_key"] != "primary", fact.value["view_key"]))
        level = _field_elevation
        noun, unit = "板说明", "条"
    elif kind == "panels":
        pool = sorted(build.panels, key=lambda fact: (order.get(fact.drawing_id, 0), fact.value["view_key"] != "primary", fact.value["view_key"]))
        level = _panel_elevation
        noun, unit = "板区格", "个"
    else:
        pool = sorted(build.instances, key=lambda fact: (_mark_order(fact.value["mark_key"]), order.get(fact.drawing_id, 0)))
        level = _instance_elevation
        noun, unit = "编号板", "块"
    found = _Selection()
    for fact in pool:
        if drawing and not _on_sheet(fact, drawing):
            continue
        if kind == "instances" and args.mark_key and fact.value["mark_key"] != args.mark_key:
            continue
        if kind == "panels" and args.classification and fact.value["classification"]["value"] != args.classification:
            continue
        notes: dict[str, Any] = {}
        if args.elevation is not None:
            state = level(fact.value, args.elevation)
            if state == "no":
                continue
            if state == "undetermined":
                found.undetermined.append((fact, []))
                continue
            if state:
                notes["elevation_match"] = state
        found.items.append((fact, notes))
    selected = found.items
    chunk, total, more = _page_items(selected, args)
    cards = [{**_card(run, card_of, fact), **notes} for fact, notes in chunk]
    _paging_notes(run, total, len(cards), more)
    elevation = _num(args.elevation) if args.elevation is not None else ""
    pending = sum(1 for _, notes in selected if notes.get("elevation_match") == "pending_exception")
    if pending:
        run.warn(
            f"elevation_pending_exception：{pending} {unit}{noun}的板面标高按默认值不是 {elevation} m，但有没在图上定位范围的"
            "例外条款，其标高等于该值或没写标高，可能适用；已列出并标 elevation_match: pending_exception，条款见 pending。"
        )
    if found.undetermined:
        run.warn(
            f"elevation_undetermined：{len(found.undetermined)} {unit}{noun}没有读到板面标高，无法按标高判断是否为 {elevation} m；"
            "它们不算命中，单列在 data.elevation_undetermined。"
        )

    def brief(fact: _Fact, _names: list[str]) -> dict[str, Any]:
        value = fact.value
        return _slim({
            "fact_ref": run.ref(fact.key),
            "drawing": value.get("formal_number") or value.get("drawing_id"),
            "view": None if value.get("view_key") in (None, "primary") else value.get("view_key"),
            "mark": value.get("mark"),
            "bay": _bay_text(value.get("grid_bay")) if fact.kind == SLAB_PANEL_KIND else None,
            "classification": (value.get("classification") or {}).get("value") if fact.kind == SLAB_PANEL_KIND else None,
            "not_refreshed": _numbers(run, fact.stale) if fact.stale else None,
        })

    undetermined = _undetermined_block(run, found, brief, "没有读到板面标高")
    scope_fields = [fact for fact in build.fields if not drawing or fact.drawing_id == drawing]
    _slab_quality(run, scope_fields if kind != "instances" else [], [fact for fact, _ in chunk])
    running = run.ledger.block()["status"] == "running"  # the page then asks not to call assist.resolve again
    for fact, _ in chunk:
        if fact.kind != SLAB_FIELD_KIND or not fact.value["unparsed_clauses"]:
            continue
        read = clauses.get(fact.drawing_id, _Assist(run.ledger.default))
        if read.off:
            run.warn(TASK_OFF_TEXT[SLAB_NOTE_CLAUSE_TASK])
            break
        if read.status == "not_run" and not read.failed and not running:
            number = run.number(fact.drawing_id)
            run.hint(ASSIST_TOOL, f"{number} 有板说明未能解析，可让辅助解析条款后再查本工具",
                     {"task": SLAB_NOTE_CLAUSE_TASK, DRAWING_IDS_FIELD: [number]})
            break
    def on_this_sheet(conflict: Mapping[str, Any]) -> bool:
        subject = build.by_key.get(conflict["subject_key"])
        return not drawing or drawing in conflict["drawings"] or (subject is not None and _on_sheet(subject, drawing))

    scoped = [
        conflict for conflict in build.conflicts
        if on_this_sheet(conflict)
        and (kind != "instances" or not args.mark_key or mark_key(conflict.get("mark") or "") == args.mark_key)
    ]
    on_page = {fact.key for fact, _ in chunk}
    relevant = [conflict for conflict in scoped if conflict["subject_key"] in on_page]
    conflicts = [_slab_conflict_card(run, conflict) for conflict in relevant[:CONFLICTS_PER_PAGE]]
    if relevant:
        run.warn("value_conflict：" + _listed([
            f"{_conflict_subject(run, conflict)}（{'、'.join(_numbers(run, conflict['drawings']))} 上 {len(conflict['values'])} 种说法）"
            for conflict in relevant
        ]) + "，两侧都保留，未合并。")
    if len(relevant) > len(conflicts):
        run.warn(
            f"conflicts_more：本页条目共有 {len(relevant)} 处取值冲突，conflicts 只列出前 {len(conflicts)} 处；"
            "其余冲突的两侧取值在各自卡片里（evidence、conflicts 或 candidates）。"
        )
    elsewhere = [conflict for conflict in scoped if conflict["subject_key"] not in on_page]
    if elsewhere:
        run.warn(
            f"conflicts_elsewhere：本查询范围内另有 {len(elsewhere)} 处取值冲突涉及不在本页的条目（"
            + _listed([_conflict_subject(run, conflict) for conflict in elsewhere])
            + "），换 result_kind 或翻页可见。"
        )
    sheets = [drawing] if drawing else list(build.slab_sheets)
    counts = {**_slab_counts(build, drawing), "matched": total}
    if args.elevation is not None:
        counts["elevation_undetermined"] = len(found.undetermined)
    data: dict[str, Any] = {
        "result_kind": kind,
        "drawing_id": run.number(drawing),
        "card_defaults": dict(PANEL_CARD_DEFAULTS) if kind == "panels" else None,
        "counts": counts,
        "conflicts": conflicts,
        "coverage": {
            run.number(key): _slim({
                "status": build.coverage[key].value["status"], "uncovered": build.coverage[key].value["uncovered"],
                "not_refreshed": _numbers(run, build.coverage[key].stale) if build.coverage[key].stale else None,
            })
            for key in sheets if key in build.coverage
        },
        "drawings": _drawings_block(run, [fact.drawing_id for fact, _ in chunk]),
    }
    if undetermined:
        data["elevation_undetermined"] = undetermined
    if not cards:
        return _slab_empty(run, data, kind, noun, scope, total, found)
    shown_from = (args.page - 1) * args.limit + 1
    extra = ""
    if kind != "instances":
        panels = data["counts"]["panels"]
        extra = f"区格 板 {panels['slab']}、洞 {panels['void']}、未定 {panels['unresolved']}；"
    if found.undetermined:
        extra += f"另有 {len(found.undetermined)} 条无法按标高判断（见 data.elevation_undetermined）；"
    cross = _cross_page(run, [fact.key for fact, _ in chunk], data, cards, shown_from)
    if cross:
        extra += f"{cross}；"
    if kind == "instances":
        definitions = _slab_definitions(run, [*(fact.value["mark_key"] for fact, _ in chunk), *([args.mark_key] if args.mark_key else [])])
        if definitions:
            data["same_mark_definitions"] = definitions
    summary = (
        f"{noun} {total} {unit}（{scope}），本页第 {shown_from}–{shown_from + len(cards) - 1} 条；{extra}"
        f"Ground 新写 {run.written.written}、复用 {run.written.reused}。"
    )
    return _finish(run, summary, data, cards, total=total, more=more)


def _slab_empty(
    run: _Run, data: dict[str, Any], kind: str, noun: str, scope: str, total: int, found: _Selection | None = None,
) -> dict[str, Any]:
    build: _SlabBuild = run.build
    drawing = run.drawing
    sheets = "、".join(_numbers(run, build.slab_sheets))
    if total:
        return _finish(run, f"{noun}共 {total} 条，第 {run.args.page} 页没有内容。", data, [], total=total, more=False,
                       reason="page_out_of_range", recovery="把 page 改回有效范围。")
    unsure = _empty_unsure(run, data, noun, scope, found)
    if unsure is not None:
        return unsure
    fields = [fact for fact in build.fields if not drawing or fact.drawing_id == drawing]
    marked = [fact for fact in build.instances if not drawing or _on_sheet(fact, drawing)]
    target = {DRAWING_IDS_FIELD: [run.number(drawing)]} if drawing else {}
    if not fields and not marked:
        if drawing and build.slab_sheets:
            run.hint(run.capability_id, f"板平面图和带编号板的基础图是 {sheets}", {DRAWING_IDS_FIELD: [run.number(build.slab_sheets[0])]})
        return _finish(run, f"{scope} 上没有板的说明，也没有板号。", data, [], total=0, more=False,
                       reason="no_slab_definition_on_sheet", recovery=f"板请查 {sheets or '（本项目没有板图）'}。")
    if kind in ("fields", "panels") and not fields:
        run.hint(run.capability_id, f"{scope} 上的编号板", {**target, "result_kind": "instances"})
        return _finish(run, f"{scope} 上没有板平面说明，只有编号板。", data, [], total=0, more=False,
                       reason="no_slab_field_on_sheet", recovery="改用 result_kind = instances 查看编号板。")
    if kind == "panels" and all(fact.value["panel_status"] != "panels" for fact in fields):
        run.hint(run.capability_id, f"{scope} 的板说明（默认值与例外）", {**target, "result_kind": "fields"})
        return _finish(run, f"{scope} 未能划分板区格。", data, [], total=0, more=False,
                       reason="subview_grid_unresolved", recovery="改用 result_kind = fields 查看说明里的默认值与例外。")
    if kind == "instances" and not marked:
        run.hint(run.capability_id, f"{scope} 的板说明", {**target, "result_kind": "fields"})
        return _finish(run, f"{scope} 上没有编号板。", data, [], total=0, more=False,
                       reason="no_marked_slab_on_sheet", recovery="改用 result_kind = fields 或 panels 查看板。")
    if not (run.args.mark or run.args.elevation is not None or run.args.classification):
        return _finish(run, f"{scope} 上没有{noun}。", data, [], total=0, more=False,
                       reason="nothing_read", recovery=f"板图是 {sheets or '（无）'}。")
    return _finish(run, f"{scope} 上没有符合条件的{noun}。", data, [], total=0, more=False,
                   reason="no_match", recovery="放宽 mark、elevation_m 或 classification 条件再查。")


# --------------------------------------------------------------------------- executors


@dataclass(frozen=True)
class _Tool:
    capability_id: str
    schema: Mapping[str, Any]
    result_kinds: tuple[str, ...]
    fact_kinds: tuple[str, ...]
    memo: _Memo
    build: Callable[[Any, str], Any]
    respond: Callable[[_Run, Any], dict[str, Any]]
    sheets: Callable[[Any], Sequence[str]]
    noun: str
    assist_task: str  # the assist task whose proposals the tool shows


_COLUMN_TOOL = _Tool(
    COLUMN_EXTRACTOR_ID, COLUMN_EXTRACTOR_INPUT_SCHEMA, COLUMN_RESULT_KINDS, COLUMN_FACT_KINDS, _COLUMN_MEMO,
    _build_columns, _respond_columns, lambda build: build.column_sheets, "柱", LEVEL_ALIAS_TASK,
)
_SLAB_TOOL = _Tool(
    SLAB_EXTRACTOR_ID, SLAB_EXTRACTOR_INPUT_SCHEMA, SLAB_RESULT_KINDS, SLAB_FACT_KINDS, _SLAB_MEMO,
    _build_slabs, _respond_slabs, lambda build: build.slab_sheets, "板", SLAB_NOTE_CLAUSE_TASK,
)


def _bad_input(tool: _Tool, error: _BadInput) -> dict[str, Any]:
    return wrap_error(
        tool.capability_id, "invalid_args", str(error),
        details={"reason": "invalid_input", **error.details},
        recovery_hint="按工具说明修正参数后再调用。",
    )


def _unknown_drawing(tool: _Tool, build: Any, token: str) -> dict[str, Any]:
    available = [build.drawings.get(drawing, {}).get("number") or drawing for drawing in tool.sheets(build)]
    catalog = catalog_with({}, (
        (drawing, str(info.get("number") or ""), str(info.get("title") or "")) for drawing, info in build.drawings.items()
    ))
    try:
        resolve_drawing_scope([token], catalog)
    except DrawingScopeError as error:
        envelope = scope_error(tool.capability_id, error)
    else:  # the catalog knows the token but the reading has no such sheet
        envelope = wrap_error(tool.capability_id, "invalid_args", f"不认识图号「{token}」。", details={"reason": "unknown_drawing"})
    envelope["error"]["message"] += f"读到{tool.noun}的图：{'、'.join(available) or '（无）'}。"
    envelope["error"]["details"]["drawings_with_members"] = available
    return envelope


def _scope_missing(tool: _Tool) -> dict[str, Any]:
    try:
        resolve_drawing_scope(None, {})
    except DrawingScopeError as error:
        return scope_error(tool.capability_id, error)
    raise AssertionError("an empty drawing_ids always fails")


def _too_many(tool: _Tool, count: int) -> dict[str, Any]:
    try:
        resolve_drawing_scope([f"#{index}" for index in range(count)], {})
    except DrawingScopeError as error:
        return scope_error(tool.capability_id, error)
    raise AssertionError(f"more than {DRAWING_IDS_MAX} drawing_ids always fail")


def _resolve_drawing(token: str, port: Any, drawings: Mapping[str, Mapping[str, Any]]) -> str | None:
    text = token.removeprefix("drawing:").strip()
    resolver = getattr(port, "resolve_drawing_id", None)
    found = resolver(text) if callable(resolver) else None
    if found is None:
        if text in drawings:
            found = text
        else:
            found = next((key for key, info in drawings.items() if info.get("number") == text), None)
    return found if found in drawings else None


def _project_ref(context: Any) -> str | None:
    scope = getattr(context, "scope", None) or getattr(getattr(context, "action", None), "scope", None)
    value = scope.get("project_ref") if isinstance(scope, Mapping) else getattr(scope, "project_ref", None)
    text = str(value or "").strip()
    return text or None


def _port_of(source: Any) -> Any | None:
    port = source() if source is not None and not hasattr(source, "drawing_ids") and callable(source) else source
    if port is None or getattr(port, "available", True) is False:
        return None
    return port


def _overlay_default(overlay: Any, task_id: str) -> str:
    """A page's assist status when it reads no task: ``disabled`` without an overlay, with
    one switched off, or with the tool's task switched off for the project."""

    if overlay is None or getattr(overlay, "enabled", True) is False or _task_off(overlay, task_id):
        return "disabled"
    return "not_run"


def _render(
    tool: _Tool,
    build: Any,
    written: _Written,
    arguments: Mapping[str, Any],
    *,
    project_ref: str,
    overlay: AssistOverlayReader | None = None,
    port: Any = None,
    lookup: Callable[[str], Mapping[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """One page of a reading already written to Ground (the executor's second half); several
    drawings give one page per drawing, grouped (``_grouped``)."""

    try:
        args = _parse_args(arguments, tool.schema, tool.result_kinds)
    except _BadInput as error:
        return _bad_input(tool, error)
    view = _with_ground(build, written)
    drawings: list[str] = []
    for token in args.drawings:
        drawing = _resolve_drawing(token, port, view.drawings)
        if drawing is None:
            return _unknown_drawing(tool, view, token)
        if drawing not in drawings:
            drawings.append(drawing)
    for ref in args.fact_refs:
        fact = view.by_key.get(_ref_key(ref))
        drawings.extend(sorted(_member_sheets(fact) - set(drawings)) if fact is not None else ())
    scope = frozenset(drawings) or None
    if scope is not None:
        written = written.scoped(view, scope)
    if len(drawings) <= 1 or args.fact_refs:
        return _render_one(
            tool, view, written, args, drawings[0] if len(drawings) == 1 and not args.fact_refs else None,
            scope=scope, project_ref=project_ref, overlay=overlay, lookup=lookup,
        )
    budget = INLINE_BUDGET // len(drawings)

    def page_of(drawing: str) -> dict[str, Any]:
        number = (view.drawings.get(drawing) or {}).get("number") or drawing
        return _render_one(
            tool, view, written, _replace_args(args, drawings=(number,)),
            drawing, scope=scope, project_ref=project_ref, overlay=overlay, lookup=lookup, budget=budget,
        )

    return _grouped(tool, view, written, args, list(zip(drawings, in_parallel(page_of, drawings))))


def _render_one(
    tool: _Tool,
    view: Any,
    written: _Written,
    args: _Args,
    drawing: str | None,
    *,
    scope: frozenset[str] | None,
    project_ref: str,
    overlay: AssistOverlayReader | None,
    lookup: Callable[[str], Mapping[str, Any] | None] | None,
    budget: int | None = None,
) -> dict[str, Any]:
    budget = INLINE_BUDGET if budget is None else budget

    def respond(current: _Args) -> dict[str, Any]:
        ledger = _AssistLedger(default=_overlay_default(overlay, tool.assist_task))
        run = _Run(tool.capability_id, view, written, current, project_ref, drawing, ledger, lookup=lookup, scope=scope)
        return tool.respond(run, overlay)

    envelope = respond(args)
    if host_rendered_bytes(envelope) <= budget or int(envelope["counts"].get("returned") or 0) <= 1:
        return envelope
    if "same_mark_definitions" in envelope["data"]:
        args = _replace_args(args, definitions_brief=True)
        envelope = respond(args)
        if host_rendered_bytes(envelope) <= budget:
            return envelope
    return _fit(envelope, args, respond, budget)


def _grouped(
    tool: _Tool, view: Any, written: _Written, args: _Args, pages: Sequence[tuple[str, dict[str, Any]]],
) -> dict[str, Any]:
    """One envelope for several drawings: ``data.groups`` holds each drawing's page in the order
    the drawings were named (its ``data`` plus status and summary; paging is per drawing, a next
    page is fetched with that drawing alone), ``data.items`` all cards in group order, the write
    counts once for the call. A warning every page gives is listed once as it is; one only some
    pages give names their drawing numbers."""

    groups: list[dict[str, Any]] = []
    items: list[Any] = []
    warned: dict[str, list[str]] = {}
    hints: list[dict[str, Any]] = []
    facts: list[str] = []
    total = returned = 0
    more = False
    for drawing, envelope in pages:
        info = view.drawings.get(drawing, {})
        number = info.get("number") or drawing
        data = dict(envelope.get("data") or {})
        data.pop("write", None)
        data.pop("drawing_id", None)
        group_items = list(data.pop("items", None) or ())
        group: dict[str, Any] = {
            "drawing_id": drawing, "drawing": number, "title": info.get("title"),
            "status": envelope.get("status"), "summary": envelope.get("summary"),
            "returned": len(group_items), "page": envelope.get("page"), **data,
        }
        if envelope.get("error"):
            group["error"] = envelope["error"].get("message")
        groups.append(_slim(group))
        items.extend(group_items)
        for text in envelope.get("warnings") or ():
            if number not in warned.setdefault(text, []):
                warned[text].append(number)
        hints.extend(dict(item) for item in envelope.get("next_hints") or () if isinstance(item, Mapping))
        facts.extend(str(ref) for ref in (envelope.get("refs") or {}).get("facts") or ())
        counts = envelope.get("counts") or {}
        total += int(counts.get("total") or 0)
        returned += int(counts.get("returned") or 0)
        more = more or envelope.get("status") == "truncated"
    write = next(
        (dict(envelope["data"]["write"]) for _drawing, envelope in pages
         if isinstance(envelope.get("data"), Mapping) and isinstance(envelope["data"].get("write"), Mapping)),
        written.block(),
    )
    warnings = merged_warnings(warned, len(pages))

    def gist(group: Mapping[str, Any]) -> str:
        first = str(group.get("summary") or "").split("，")[0].split("；")[0].rstrip("。")
        return first if str(group["drawing"]) in first else f"{group['drawing']} {first}"

    summary = clip_summary(
        f"{tool.noun} {len(groups)} 张图分组返回（data.groups）：" + "；".join(gist(group) for group in groups)
        + f"。Ground 新写 {write['written']}、复用 {write['reused']}。"
    )
    data = {
        "result_kind": args.result_kind,
        DRAWING_IDS_FIELD: [drawing for drawing, _ in pages],
        "groups": groups,
        "items": items,
        "write": write,
    }
    shown = [str(item["fact_ref"]) for item in items if isinstance(item, Mapping) and item.get("fact_ref")]
    refs = {"facts": list(dict.fromkeys([*shown, *facts]))[:EMITTED_REFS_MAX]} if facts else None
    if any((group.get("assist") or {}).get("status") == "running" for group in groups):
        hints = [hint for hint in hints if hint.get("tool") != ASSIST_TOOL]
    hints = hints[:3]
    if not items:
        envelope = wrap_empty(tool.capability_id, summary, data, total=total, refs=refs, warnings=warnings, next_hints=hints)
    elif more:
        envelope = wrap_truncated(
            tool.capability_id, summary, data, counts={"total": total, "returned": returned},
            refs=refs, warnings=warnings, next_hints=hints,
        )
    else:
        envelope = wrap_ok(
            tool.capability_id, summary, data, counts={"total": total, "returned": returned, "truncated": False},
            refs=refs, warnings=warnings, next_hints=hints,
        )
    if isinstance(envelope.get("data"), dict):
        envelope["data"].pop("emitted_fact_refs", None)
    return envelope


def _smaller_limits(page: int, limit: int) -> list[int]:
    """Page sizes below ``limit`` whose pages still start at this page's first item."""

    start = (page - 1) * limit
    if start == 0:
        return sorted({max(1, limit * share // 4) for share in (3, 2, 1)} | {1}, reverse=True)
    return [size for size in range(limit - 1, 0, -1) if start % size == 0]


def _fit(
    envelope: dict[str, Any], args: _Args, respond: Callable[[_Args], dict[str, Any]], budget: int | None = None,
) -> dict[str, Any]:
    """Re-render a page that exceeds the inline byte budget (a drawing's share of it when a call
    names several) with fewer items (stated in a warning)."""

    budget = INLINE_BUDGET if budget is None else budget

    if args.fact_refs:
        def expanded(count: int) -> dict[str, Any]:
            smaller = respond(_replace_args(args, expand_limit=count))
            smaller["warnings"].append(
                f"result_size_fit：全部展开会超过 {budget} 字节的返回上限，只展开了前 {count} 个 fact_ref；"
                "其余见 data.unexpanded_refs，请分批再展开。"
            )
            return smaller

        low, high = 1, min(len(args.fact_refs), FACT_REFS_MAX) - 1
        best = None
        while low <= high:
            middle = (low + high) // 2
            smaller = expanded(middle)
            if host_rendered_bytes(smaller) <= budget:
                best, low = smaller, middle + 1
            else:
                high = middle - 1
        return best if best is not None else expanded(1)
    clamped = []
    if args.requested_limit is not None and args.requested_limit > args.limit_cap:
        clamped = _limit_warnings(args)
    for size in _smaller_limits(args.page, args.limit):
        page = (args.page - 1) * args.limit // size + 1
        smaller = respond(_replace_args(args, limit=size, page=page, requested_limit=size))
        smaller["warnings"][:0] = [*clamped, (
            f"result_size_fit：limit {args.limit} 的这一页超过 {budget} 字节的返回上限，已改为 limit {size} 的第 {page} 页"
            f"（内容与原页开头相同）；继续翻页请用 limit = {size}、page = {page + 1}。"
        )]
        if host_rendered_bytes(smaller) <= budget or size == 1:
            return smaller
        envelope = smaller
    return envelope


def _replace_args(args: _Args, **changes: Any) -> _Args:
    return _Args(**{**args.__dict__, **changes})


def _execute(
    tool: _Tool,
    arguments: Mapping[str, Any] | None,
    context: Any,
    *,
    entity_port: Any,
    ground_writer: Any,
    assist_overlay: AssistOverlayReader | None,
) -> dict[str, Any]:
    arguments = dict(arguments or {})
    try:
        args = _parse_args(arguments, tool.schema, tool.result_kinds)
    except _BadInput as error:
        return _bad_input(tool, error)
    port = _port_of(entity_port)
    if port is None or not port.drawing_ids():
        return wrap_error(
            tool.capability_id, "precondition_missing", "图纸编译产物（presenter-view）不可用，读不到图纸。",
            details={"reason": "precondition_missing"},
            recovery_hint="先完成图纸编译、生成 presenter-view，再调用本工具。",
        )
    writer = getattr(context, "writer", None) or ground_writer
    if writer is None or not callable(getattr(writer, "fact_batch", None)):
        return wrap_error(
            tool.capability_id, "precondition_missing", "本次调用没有可用的 Ground 写入器。",
            details={"reason": "precondition_missing"},
            recovery_hint="本工具要作为已登记的 Ground 写入者运行；请通过能力目录调用。",
        )
    project_ref = _project_ref(context)
    if project_ref is None:
        return wrap_error(
            tool.capability_id, "precondition_missing", "调用缺少项目范围（project_ref）。",
            details={"reason": "precondition_missing"},
            recovery_hint="在项目会话里调用本工具。",
        )
    if not args.drawings:
        return _scope_missing(tool)
    if len(args.drawings) > DRAWING_IDS_MAX:
        return _too_many(tool, len(args.drawings))
    build = _built(tool.memo, tool.build, port, project_ref)
    lost = _entities_missing(writer, tool.capability_id, build, port, tool.fact_kinds)
    drawings: list[str] = []
    for token in args.drawings:
        drawing = _resolve_drawing(token, port, {**build.drawings, **lost})
        if drawing is None:
            return _unknown_drawing(tool, build, token)
        drawings.append(drawing)
    written = _write(writer, context, tool.capability_id, build, tool.fact_kinds, lost)
    return _render(
        tool, build, written, arguments, project_ref=project_ref, overlay=assist_overlay, port=port,
        lookup=_revision_reader(context, writer),
    )


def _revision_reader(context: Any, writer: Any) -> Callable[[str], Mapping[str, Any] | None]:
    """The value of a Ground revision by ref: from the call's Ground index (``context.index``),
    else from the writer's store (the writer itself reads only latest revisions); None when
    neither has it."""

    index = getattr(context, "index", None)
    store = getattr(writer, "_store", None)

    def read(ref: str) -> Mapping[str, Any] | None:
        for source, method in ((index, "get"), (store, "get_record")):
            getter = getattr(source, method, None)
            if not callable(getter):
                continue
            try:
                record = getter(ref)
            except Exception:  # noqa: BLE001 - a source that cannot answer is no answer
                continue
            value = record.get("value") if isinstance(record, Mapping) else getattr(record, "value", None)
            if isinstance(value, Mapping):
                return value
        return None

    return read


def _executor(tool: _Tool, name: str, entity_port: Any, assist_overlay: Any, ground_writer: Any) -> Callable[..., dict[str, Any]]:
    def execute(arguments: Mapping[str, Any], context: Any) -> dict[str, Any]:
        errors = getattr(assist_overlay, "errors", None)
        if isinstance(errors, list):
            errors.clear()  # the overlay lives as long as the tools/invoke registry, call after call
        return _execute(
            tool, arguments, context,
            entity_port=entity_port, ground_writer=ground_writer, assist_overlay=assist_overlay,
        )

    execute.__name__ = execute.__qualname__ = name
    execute.capability_id = tool.capability_id  # type: ignore[attr-defined]
    execute.enabled = True  # type: ignore[attr-defined]
    execute.read_only = False  # type: ignore[attr-defined]
    execute.deterministic = True  # type: ignore[attr-defined]
    return execute


def make_column_extractor_executor(
    entity_port: Any = None,
    *,
    assist_overlay: AssistOverlayReader | None = None,
    ground_writer: Any = None,
) -> Callable[[Mapping[str, Any], Any], dict[str, Any]]:
    """Executor of ``extract.column_extractor``.

    ``entity_port`` is a sheet entity port (``CompilerSheetEntityPort``) or a zero-argument
    callable returning one; ``ground_writer`` is used only when the call context has no
    writer; ``assist_overlay`` is the read-only overlay reader (never a model runner).
    """

    return _executor(_COLUMN_TOOL, "execute_column_extractor", entity_port, assist_overlay, ground_writer)


def make_slab_extractor_executor(
    entity_port: Any = None,
    *,
    assist_overlay: AssistOverlayReader | None = None,
    ground_writer: Any = None,
) -> Callable[[Mapping[str, Any], Any], dict[str, Any]]:
    """Executor of ``extract.slab_extractor`` (same dependencies as the column executor)."""

    return _executor(_SLAB_TOOL, "execute_slab_extractor", entity_port, assist_overlay, ground_writer)


__all__ = [
    "ASSIST_TOOL",
    "AssistOverlayReader",
    "CAPABILITY_VERSION",
    "COLUMN_COVERAGE_KIND",
    "COLUMN_EXTRACTOR_ID",
    "COLUMN_EXTRACTOR_INPUT_SCHEMA",
    "COLUMN_EXTRACTOR_PURPOSE",
    "COLUMN_FACT_KINDS",
    "COLUMN_FAILURE_MODES",
    "COLUMN_INSTANCE_KIND",
    "COLUMN_RESULT_KINDS",
    "COLUMN_SLAB_DATA_PROPERTIES",
    "COLUMN_SLAB_OUTPUT_SCHEMA",
    "CONFLICTS_PER_PAGE",
    "ELEVATION_TOLERANCE_M",
    "FACT_REFS_MAX",
    "LEVEL_ALIAS_TASK",
    "MEMBER_SOURCE_REVISION",
    "PAGE_LIMIT_DEFAULT",
    "PAGE_LIMIT_MAX",
    "PANEL_GEOMETRY_LIMIT_MAX",
    "PANEL_CARD_DEFAULTS",
    "RETIRED_REASON",
    "SCHEDULE_ROW_KIND",
    "SLAB_CLASSIFICATIONS",
    "SLAB_COVERAGE_KIND",
    "SLAB_EXTRACTOR_ID",
    "SLAB_EXTRACTOR_INPUT_SCHEMA",
    "SLAB_EXTRACTOR_PURPOSE",
    "SLAB_FACT_KINDS",
    "SLAB_FAILURE_MODES",
    "SLAB_FIELD_KIND",
    "SLAB_INSTANCE_KIND",
    "SLAB_NOTE_CLAUSE_TASK",
    "SLAB_PANEL_KIND",
    "SLAB_RESULT_KINDS",
    "clear_column_slab_memo",
    "column_extractor_spec",
    "cross_value_entry",
    "cross_value_subject",
    "make_column_extractor_executor",
    "make_slab_extractor_executor",
    "slab_extractor_spec",
]
