"""Read-only capability for a complete, drawing-governed plan review.

The executor accepts only the identity of an already ingested plan.  Both
scheme parameters and drawing candidates are loaded from Ground; callers
cannot inject a file path or drawing value into the comparison.  Ground facts
are adapted to the shared structure-candidate contract and passed to
``full_plan_review`` without writing any verdict back to Ground.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from cdm_ir.capabilities.column_slab_tools import cross_value_entry, cross_value_subject
from cdm_ir.capabilities.drawing_scope import (
    DRAWING_IDS_FIELD,
    DrawingScope,
    DrawingScopeError,
    catalog_with,
    elsewhere_hints,
    elsewhere_warning,
    prepend_hints,
    resolve_drawing_scope,
    scope_error,
)
from cdm_ir.capabilities.envelope import (
    SUMMARY_MAX,
    empty_counts,
    empty_refs,
    wrap_empty,
    wrap_error,
    wrap_ok,
    wrap_truncated,
)
from cdm_ir.capabilities.paging import limit_warnings as page_limit_warnings
from cdm_ir.capabilities.plan_tools import (
    IncompletePlanIndexError,
    _context_scope,
    _latest_facts,
    _resolve_index,
    _value,
)
from cdm_ir.capabilities.wall_hints import project_ref_of, wall_class, wall_evidence
from cdm_ir.disciplines.structure.extractors.contracts import (
    CANDIDATE_SCHEMA_VERSION,
    COVERAGE_SCHEMA_VERSION,
    canonical_property,
    make_candidate,
    make_source,
    validate_candidate,
)
from cdm_ir.disciplines.structure.extractors.general_rules import GENERAL_NOTE_PROPERTY
from cdm_ir.kernel.contracts import canonical_hash
from cdm_ir.plan.claims import _operator_modality, _scope_from_text, _subject_from_text
from cdm_ir.review.evidence_boxes import (
    CROSS_SHEET_VALUE_KIND,
    DrawingInfo,
    drawing_catalog,
    formal_number_key,
    resolve_drawing_id,
)
from cdm_ir.review.full_audit import FINDING_CLASSES, full_plan_review


CAPABILITY_ID = "review.full_plan_against_drawings"
DRAWING_EVIDENCE_CAPABILITY_ID = "review.drawing_evidence_for_plan"
# A full page has to stay under the DSH host's 50,000-byte inline limit as
# rendered: on real drawings the heaviest page of 20 finding cards comes to
# ~45 KB, and of 20 drawing-evidence cards to ~42 KB.
MAX_FINDING_CARDS = 20
MAX_EVIDENCE_CARDS = 20
MAX_COVERAGE_DETAILS = 20
MAX_RELATED_PLAN_CLAIMS = 3
RAW_TEXT_MAX = 240
# General notes (note.general) carry no value and outnumber the decidable cards (564 of 1,283
# on a real project), so a page serves only the notes related to the request: those of the
# property group's topics, or all notes of the named drawings. At most this many a page, after
# the decidable cards.
RELATED_NOTES_PER_PAGE = 5
# Review topics in review order. A note belongs to a topic when its clause holds one of the
# words; within a topic the words take turns, so each word's first note comes early.
NOTE_TOPICS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("防水等级与抗渗", ("防水等级", "抗渗", "防水混凝土", "防水层")),
    ("配合比与坍落度", (
        "水胶比", "水灰比", "砂率", "坍落度", "灰砂比", "配合比", "水泥用量", "胶凝材料", "含气量", "入泵",
    )),
    ("保护层", ("保护层",)),
    ("后浇带", ("后浇带",)),
    ("施工缝", ("施工缝", "止水", "界面处理")),
    ("大体积与温控", ("大体积", "温差", "测温", "温控", "水化热", "温升", "中心温度", "温度筋")),
    ("外加剂与掺合料", ("膨胀剂", "外加剂", "掺合料", "减水剂", "粉煤灰", "矿渣粉", "硅粉", "缓凝剂", "引气剂")),
    ("养护", ("养护", "保湿")),
    ("冬期施工", ("冬期", "冬季", "负温", "防冻", "入模温度", "蓄热", "受冻")),
)
ALL_NOTE_TOPICS = tuple(name for name, _words in NOTE_TOPICS)
PROPERTY_NOTE_TOPICS: dict[str, tuple[str, ...]] = {
    "durability.impermeability_grade": ("防水等级与抗渗",),
    "waterproof_concrete_required": ("防水等级与抗渗", "配合比与坍落度"),
    "material.concrete_type": ("配合比与坍落度", "大体积与温控"),
    "material.concrete.grade": ("大体积与温控",),
    "concrete_admixture": ("外加剂与掺合料", "配合比与坍落度"),
    "durability.concrete_cover": ("保护层",),
    "post_cast_strip_type": ("后浇带",),
    "post_cast_strip_earliest_closure_time": ("后浇带",),
    "construction_joint_presence": ("施工缝",),
    "detail_reference": ("施工缝",),
}
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
ALLOWED_PARAMETERS = frozenset({"inbox_entry_id", DRAWING_IDS_FIELD, "filters", "coverage"})
PRIORITIES = frozenset({"P0", "P1", "insufficient"})
PLAN_COVERAGE_STATUSES = frozenset({"complete", "partial"})

# ``structure_extraction_candidate`` is the common contract name.  The two
# additional names are accepted while P1/P2 extractors converge on that
# publication kind; all payloads must still pass the exact common schema.
DRAWING_CANDIDATE_FACT_KINDS = (
    "structure_extraction_candidate",
    "structure_fact_candidate",
    "structure_review_candidate",
)
DRAWING_COVERAGE_FACT_KINDS = (
    "structure_extraction_coverage",
    "structure_fact_coverage",
)
PLAN_COVERAGE_FACT_KINDS = (
    "plan_extraction_coverage",
    "plan_claim_coverage",
)
PLAN_CLAIM_FACT_KINDS = ("plan_structure_claim",)
# Values the column / slab extractors took from other drawings for their members: one card a
# reading, naming at most this many member groups it is for. Rule-taken, they always go to the
# model, with this as the reason.
CROSS_SUBJECTS_LISTED = 5
CROSS_SHEET_REASON = "cross_sheet_value"
_CROSS_OBJECT_CLASSES = {
    "column_instance": "column", "column_schedule_row": "column", "marked_slab": "slab", "slab_panel": "slab",
}

_PLAN_PARAM_PROPERTY = {
    "member_mark": "identity.mark",
    "concrete_grade": "material.concrete.grade",
    "section_mm": "geometry.section",
    "slab_thickness": "geometry.thickness",
    "stirrup": "reinforcement.stirrup",
    "bar_grade": "reinforcement.grade",
    "top_elevation": "geometry.top_elevation",
    "span": "geometry.span",
    "axis_ref": "scope.axis",
    "storey_height": "vertical.storey_height",
    "formwork_height": "temporary.formwork_height",
    "prop_spacing": "temporary.prop_spacing",
    "prop_step": "temporary.prop_step",
    "design_load": "load.design",
    "monitor_threshold": "monitor.threshold",
}

def review_executors(
    index: Any | None = None, *, compiler_outputs_dir: Any | None = None, assist_overlay: Any | None = None,
) -> dict[str, Any]:
    """Return the executor mapping used by the central capability registry."""

    return {
        CAPABILITY_ID: make_full_plan_review_executor(index, compiler_outputs_dir=compiler_outputs_dir),
        DRAWING_EVIDENCE_CAPABILITY_ID: make_drawing_evidence_executor(
            index, compiler_outputs_dir=compiler_outputs_dir, assist_overlay=assist_overlay,
        ),
    }


def make_drawing_evidence_executor(
    bound_index: Any | None = None, *, compiler_outputs_dir: Any | None = None, assist_overlay: Any | None = None,
):
    """Page drawing-parsed facts for a model reading the original plan.

    Candidates name their drawing by its internal id (``6D8D4``); the drawing
    catalog of ``compiler_outputs_dir`` and the candidates' own title-block
    numbers let drawing_ids also take the formal number (``06/33``
    or ``6/33``), and give every card of a catalogued drawing that number.
    A page on walls carries the wall tool's verified walls (``data.walls``)
    read from ``assist_overlay``.
    """

    def execute_drawing_evidence(
        parameters: Mapping[str, Any], context: Any,
    ) -> dict[str, Any]:
        allowed = {"inbox_entry_id", DRAWING_IDS_FIELD, "filters"}
        unknown = sorted(set(parameters) - allowed)
        if unknown:
            return wrap_error(
                DRAWING_EVIDENCE_CAPABILITY_ID,
                "invalid_args",
                f"只允许 inbox_entry_id、{DRAWING_IDS_FIELD} 和 filters；方案值不得作为图纸输入。",
                details={"unknown": unknown, "allowed": sorted(allowed)},
            )
        inbox_entry_id = str(parameters.get("inbox_entry_id") or "").strip()
        if not inbox_entry_id:
            return wrap_error(
                DRAWING_EVIDENCE_CAPABILITY_ID,
                "invalid_args",
                "缺少已入库方案的 inbox_entry_id。",
            )
        raw_filters = parameters.get("filters")
        if raw_filters is not None and not isinstance(raw_filters, Mapping):
            return wrap_error(
                DRAWING_EVIDENCE_CAPABILITY_ID, "invalid_args", "filters 必须是对象。",
            )
        filters = dict(raw_filters or {})
        allowed_filters = {"offset", "limit", "properties", "object_classes", "review_routes"}
        unknown_filters = sorted(set(filters) - allowed_filters)
        if unknown_filters:
            return wrap_error(
                DRAWING_EVIDENCE_CAPABILITY_ID,
                "invalid_args",
                "filters 包含未知字段。",
                details={
                    "unknown": unknown_filters,
                    "allowed": sorted(allowed_filters),
                },
            )
        for key in ("properties", "object_classes", "review_routes"):
            if filters.get(key) is not None and not _is_string_list(filters.get(key)):
                return wrap_error(
                    DRAWING_EVIDENCE_CAPABILITY_ID,
                    "invalid_args",
                    f"filters.{key} 必须是字符串数组。",
                )
        try:
            offset = int(filters.get("offset") or 0)
            limit = int(filters.get("limit") or MAX_EVIDENCE_CARDS)
        except (TypeError, ValueError):
            return wrap_error(
                DRAWING_EVIDENCE_CAPABILITY_ID,
                "invalid_args",
                "filters.offset 和 filters.limit 必须是整数。",
            )
        if offset < 0 or limit < 1:
            return wrap_error(
                DRAWING_EVIDENCE_CAPABILITY_ID,
                "invalid_args",
                f"offset 必须为非负整数，limit 必须为正整数（每页最多 {MAX_EVIDENCE_CARDS}）。",
            )
        requested_limit, limit = limit, min(limit, MAX_EVIDENCE_CARDS)
        index = _resolve_index(context, bound_index)
        if index is None:
            return wrap_error(
                DRAWING_EVIDENCE_CAPABILITY_ID,
                "precondition_missing",
                "Ground 索引不存在，请先建立图纸解析索引。",
            )
        scope = _context_scope(context)
        try:
            documents = [
                row for row in _latest_facts(index, "plan_doc", scope)
                if str(_value(row).get("inbox_entry_id") or "") == inbox_entry_id
            ]
            candidate_rows = [
                row for row in _latest_many(index, DRAWING_CANDIDATE_FACT_KINDS, scope)
                if _publication_is_active(row)
            ]
            cross_rows = [
                row for row in _latest_facts(index, CROSS_SHEET_VALUE_KIND, scope)
                if _publication_is_active(row)
            ]
        except IncompletePlanIndexError as error:
            return wrap_error(
                DRAWING_EVIDENCE_CAPABILITY_ID,
                "precondition_missing",
                "Ground 索引不支持完整扫描，拒绝返回可能截断的图纸证据。",
                details={"reason": str(error)},
            )
        if not documents:
            return wrap_error(
                DRAWING_EVIDENCE_CAPABILITY_ID,
                "not_found",
                f"未知 inbox_entry_id：{inbox_entry_id}。",
            )
        try:
            candidates = [_drawing_candidate(row) for row in candidate_rows]
        except (TypeError, ValueError) as error:
            return wrap_error(
                DRAWING_EVIDENCE_CAPABILITY_ID,
                "precondition_missing",
                "图纸事实不符合统一候选契约。",
                details={"reason": str(error)},
            )
        properties = {
            canonical_property(item) for item in (filters.get("properties") or ())
        }
        object_classes = {
            str(item).strip() for item in (filters.get("object_classes") or ())
        }
        catalog = drawing_catalog(compiler_outputs_dir)
        try:
            scope_drawings = resolve_drawing_scope(
                parameters.get(DRAWING_IDS_FIELD), catalog_with(catalog, _candidate_drawings(candidates)),
            )
        except DrawingScopeError as error:
            return scope_error(DRAWING_EVIDENCE_CAPABILITY_ID, error)
        drawings, unknown_drawings = _wanted_drawings(scope_drawings.ids, catalog, candidates)
        review_routes = {
            str(item).strip() for item in (filters.get("review_routes") or ())
        }
        filtered: list[dict[str, Any]] = []
        notes: list[dict[str, Any]] = []
        elsewhere: dict[str, int] = {}
        for candidate in candidates:
            subject = candidate.get("subject") if isinstance(candidate.get("subject"), Mapping) else {}
            source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
            metadata = candidate.get("review_metadata") if isinstance(candidate.get("review_metadata"), Mapping) else {}
            if object_classes and str(subject.get("object_class") or "") not in object_classes:
                continue
            if review_routes and str(metadata.get("review_route") or "") not in review_routes:
                continue
            if drawings and _source_drawing(source).upper() not in drawings:
                if candidate.get("property") != GENERAL_NOTE_PROPERTY and (not properties or candidate.get("property") in properties):
                    elsewhere[_source_drawing(source)] = elsewhere.get(_source_drawing(source), 0) + 1
                continue
            if candidate.get("property") == GENERAL_NOTE_PROPERTY and GENERAL_NOTE_PROPERTY not in properties:
                notes.append(candidate)
            elif not properties or candidate.get("property") in properties:
                filtered.append(candidate)
        # A value taken from another drawing for a member on a named drawing comes along (the
        # member's drawing cites it); one for a member elsewhere does not.
        cross_values = _cross_values([row for row in cross_rows if _cross_row_drawing(row).upper() in drawings], catalog)
        for entry in cross_values:
            if object_classes and entry["subject"]["object_class"] not in object_classes:
                continue
            if review_routes and entry["review_metadata"]["review_route"] not in review_routes:
                continue
            if not properties or entry["property"] in properties:
                filtered.append(entry)
        # Unnamed notes of the named drawings: with filters.properties those of the group's topics
        # come along, without it all of them.
        topics = _note_topics(properties)
        if properties:
            related = _ranked_notes(notes, topics, catalog)
        else:
            related = _ranked_notes(notes, ALL_NOTE_TOPICS, catalog, unmatched=True)
        named_notes = [item for item in filtered if item.get("property") == GENERAL_NOTE_PROPERTY]
        note_rank = {
            id(item): rank
            for rank, item in enumerate(_ranked_notes(named_notes, ALL_NOTE_TOPICS, catalog, unmatched=True))
        }
        filtered.sort(key=lambda item: (
            (scope_drawings.order(_item_drawing(item)),) if len(scope_drawings.ids) > 1 else ()
        ) + _evidence_order(item, note_rank))
        if len(scope_drawings.ids) > 1:
            related.sort(key=lambda item: scope_drawings.order(_item_drawing(item)))
        sequence = _with_related_notes(filtered, related)
        page_rows = sequence[offset:offset + limit]
        next_offset = offset + len(page_rows)
        if next_offset >= len(sequence):
            next_offset = None
        withheld_general_notes = len(notes) - len(related)
        related_ids = {id(item) for item in related}
        related_here = sum(id(item) in related_ids for item in page_rows)
        related_later = sum(id(item) in related_ids for item in sequence[offset + len(page_rows):])
        warnings = [
            f"{'、'.join(unknown_drawings)} 上没有解析出的图纸证据卡片。"
        ] if unknown_drawings else []
        what = "符合本次筛选条件的图纸证据" if properties or object_classes or review_routes else "图纸证据"
        outside = elsewhere_warning(elsewhere, scope_drawings.catalog, what=what)
        if outside:
            warnings.append(outside)
        more_hints = elsewhere_hints(
            elsewhere, scope_drawings.catalog, tool=DRAWING_EVIDENCE_CAPABILITY_ID, args=parameters, what=what,
        )
        walls = {name for name in object_classes if wall_class(name)} | {
            str(item["subject"].get("object_class")) for item in page_rows
            if isinstance(item.get("subject"), Mapping) and wall_class(item["subject"].get("object_class"))
        }
        wall_items: list[dict[str, Any]] = []
        if walls:
            wall_items, walls_note, wall_next = wall_evidence(
                compiler_outputs_dir, assist_overlay, project_ref_of(scope), said=f"本页图纸证据涉及墙（{'、'.join(sorted(walls))}）",
            )
            more_hints.extend(wall_next)
            if walls_note:
                warnings.append(walls_note)
        warnings.extend(page_limit_warnings(
            requested_limit, MAX_EVIDENCE_CARDS, field="filters.limit",
            more=f"继续翻页请用 filters.offset = {next_offset}。" if next_offset is not None else "",
        ))
        cards = [item["card"] if "card" in item else _drawing_card(item, catalog) for item in page_rows]
        cross_here = sum("card" in item for item in page_rows)
        if cross_here:
            warnings.append(
                "contains_cross_sheet_items：kind 为 cross_sheet_value 的卡片是柱、板提取器按规则从其他图取的值，"
                "不是构件所在图写的，来源图号和原文见卡片；status 为 conflict 的卡片列出了每一句说法，"
                "照实全部报告，不要选边；记问题时 fact_refs 写卡片的 fact_ref，drawing_id 写一张来源图。"
            )
        refs = empty_refs()
        refs["facts"] = [
            str(item.get("ground_fact_ref") or "")
            for item in page_rows if str(item.get("ground_fact_ref") or "")
        ]
        data = {
            "inbox_entry_id": inbox_entry_id,
            "decision_policy": "model_compares_verbatim_plan_to_drawing_ground_truth",
            "drawings": scope_drawings.rows(),
            "drawing_evidence": cards,
            "source_counts": {
                "drawing_candidates_total": len(candidates),
                "drawing_candidates_filtered": len(sequence),
                "general_notes_total": sum(
                    1 for item in candidates if item.get("property") == GENERAL_NOTE_PROPERTY
                ),
                "general_notes_related": len(related),
                "general_notes_withheld": withheld_general_notes,
                "cross_sheet_values_total": len(cross_values),
                "cross_sheet_values_filtered": sum("card" in item for item in sequence),
            },
            "page": {
                "offset": offset,
                "limit": limit,
                "returned": len(cards),
                "next_offset": next_offset,
            },
        }
        if len(scope_drawings.ids) > 1:
            data["drawing_groups"] = _drawing_groups(scope_drawings, sequence, page_rows)
        if wall_items:
            data["walls"] = wall_items
        if related:
            data["related_general_notes"] = {
                "selected_by": "property_topics" if properties else DRAWING_IDS_FIELD,
                **({"topics": list(topics)} if properties else {}),
                "per_page_max": RELATED_NOTES_PER_PAGE,
                "on_this_page": related_here,
                "on_later_pages": related_later,
            }
        notes_here = "".join(
            f"（含{label} {count} 条）" for label, count in (("相关通则", related_here), ("跨图取值", cross_here)) if count
        )
        summary = (
            f"图纸解析证据（{scope_drawings.labels()}）：筛选后 {len(sequence)} 条，"
            f"本轮返回 {len(cards)} 条{notes_here}；未读取或结构化方案参数。"
        )
        if related_later:
            summary += f"另有相关通则 {related_later} 条在后续页，按 data.page.next_offset 翻页取。"
        if withheld_general_notes:
            warnings.append(_withheld_notes_guide(withheld_general_notes))
            pointer = f"另有通则 {withheld_general_notes} 条未返回（取法见 warnings）。"
            if len(summary) + len(pointer) <= SUMMARY_MAX:
                summary += pointer
        counts = empty_counts(
            total=len(sequence), returned=len(cards), truncated=next_offset is not None,
        )
        if not cards:
            if sequence:
                summary = (
                    f"图纸解析证据（{scope_drawings.labels()}）：筛选后 {len(sequence)} 条；"
                    f"filters.offset {offset} 已超出末尾，本轮没有内容。"
                )
            return prepend_hints(wrap_empty(
                DRAWING_EVIDENCE_CAPABILITY_ID, summary, data, total=len(sequence),
                refs=refs, warnings=warnings,
            ), more_hints)
        if next_offset is not None:
            return prepend_hints(wrap_truncated(
                DRAWING_EVIDENCE_CAPABILITY_ID, summary, data,
                counts=counts, refs=refs,
                page={
                    "page": (offset // limit) + 1,
                    "limit": limit,
                    "next": next_offset,
                },
                warnings=warnings,
            ), more_hints)
        return prepend_hints(wrap_ok(
            DRAWING_EVIDENCE_CAPABILITY_ID, summary, data,
            counts=counts, refs=refs, warnings=warnings,
        ), more_hints)

    execute_drawing_evidence.capability_id = DRAWING_EVIDENCE_CAPABILITY_ID
    execute_drawing_evidence.enabled = True
    execute_drawing_evidence.read_only = True
    execute_drawing_evidence.deterministic = True
    return execute_drawing_evidence


def make_full_plan_review_executor(
    bound_index: Any | None = None, *, compiler_outputs_dir: Any | None = None,
):
    """Build the deterministic, read-only full-plan-review executor.

    A finding's drawing_fact card takes the formal number from the drawing
    catalog of ``compiler_outputs_dir`` when the title block gives none, as
    the drawing-evidence cards do.
    """

    def execute_full_plan_review(
        parameters: Mapping[str, Any], context: Any,
    ) -> dict[str, Any]:
        validation_error = _validate_parameters(parameters)
        if validation_error is not None:
            return validation_error
        inbox_entry_id = str(parameters.get("inbox_entry_id") or "").strip()
        index = _resolve_index(context, bound_index)
        if index is None:
            return wrap_error(
                CAPABILITY_ID,
                "precondition_missing",
                "Ground 索引不存在，请先建立索引。",
            )
        scope = _context_scope(context)
        try:
            documents = [
                row for row in _latest_facts(index, "plan_doc", scope)
                if str(_value(row).get("inbox_entry_id") or "") == inbox_entry_id
            ]
            plan_rows = [
                row for row in _latest_facts(index, "plan_param", scope)
                if str(_value(row).get("inbox_entry_id") or "") == inbox_entry_id
            ]
            plan_claim_rows = [
                row for row in _latest_many(index, PLAN_CLAIM_FACT_KINDS, scope)
                if str(_value(row).get("inbox_entry_id") or "") == inbox_entry_id
            ]
            candidate_rows = [
                row for row in _latest_many(index, DRAWING_CANDIDATE_FACT_KINDS, scope)
                if _publication_is_active(row)
            ]
            coverage_rows = [
                row for row in _latest_many(index, DRAWING_COVERAGE_FACT_KINDS, scope)
                if _publication_is_active(row)
            ]
            plan_coverage_rows = [
                row for row in _latest_many(index, PLAN_COVERAGE_FACT_KINDS, scope)
                if str(_payload(row).get("inbox_entry_id") or "") == inbox_entry_id
            ]
        except IncompletePlanIndexError as error:
            return wrap_error(
                CAPABILITY_ID,
                "precondition_missing",
                "Ground 索引不支持完整扫描，拒绝返回可能截断的审查结果。",
                recovery_hint="使用标准 SQLite GroundIndex 或重建 Ground 索引后再审查。",
                details={"reason": str(error)},
            )
        if not documents:
            return wrap_error(
                CAPABILITY_ID,
                "not_found",
                f"未知 inbox_entry_id：{inbox_entry_id}。",
                recovery_hint="先调用 plan.list 获取已入库方案的 inbox_entry_id。",
                details={"inbox_entry_id": inbox_entry_id},
            )

        try:
            plan_claims = (
                [_published_plan_claim(row) for row in plan_claim_rows]
                if plan_claim_rows
                else [_plan_param_claim(row) for row in plan_rows]
            )
            drawing_candidates = [_drawing_candidate(row) for row in candidate_rows]
            drawing_coverage = [_drawing_coverage(row) for row in coverage_rows]
            named = resolve_drawing_scope(
                parameters.get(DRAWING_IDS_FIELD),
                catalog_with(drawing_catalog(compiler_outputs_dir), _candidate_drawings(drawing_candidates)),
            )
        except DrawingScopeError as error:
            return scope_error(CAPABILITY_ID, error)
        except (TypeError, ValueError) as error:
            return wrap_error(
                CAPABILITY_ID,
                "precondition_missing",
                "已发布的结构审查事实不符合统一候选/覆盖契约，已停止审查。",
                recovery_hint="重新发布通过 structure extraction contract 校验的候选与覆盖记录。",
                details={"reason": str(error)},
            )

        wanted = named.upper()
        elsewhere: dict[str, int] = {}
        for candidate in drawing_candidates:
            drawing = _item_drawing(candidate)
            if drawing and drawing.upper() not in wanted:
                elsewhere[drawing] = elsewhere.get(drawing, 0) + 1
        drawing_candidates = [item for item in drawing_candidates if _item_drawing(item).upper() in wanted]
        drawing_coverage = [
            item for item in drawing_coverage
            if not _coverage_drawing(item) or _coverage_drawing(item).upper() in wanted
        ]
        requested_plan_status = str(
            (parameters.get("coverage") or {}).get("plan_status") or ""
        ).strip()
        ground_plan_status = _ground_plan_coverage_status(plan_coverage_rows)
        plan_status = _effective_plan_coverage(requested_plan_status, ground_plan_status)
        warnings: list[str] = []
        if requested_plan_status == "complete" and ground_plan_status != "complete":
            warnings.append("plan_coverage_not_ground_verified_downgraded_to_partial")
        if not drawing_coverage:
            warnings.append("drawing_coverage_not_published")
        if not drawing_candidates:
            warnings.append("drawing_candidates_not_published")
        outside = elsewhere_warning(elsewhere, named.catalog, what="图纸事实")
        if outside:
            warnings.append(outside)
        more_hints = elsewhere_hints(elsewhere, named.catalog, tool=CAPABILITY_ID, args=parameters, what="图纸事实")

        review = full_plan_review(
            plan_claims,
            drawing_candidates,
            drawing_coverage=drawing_coverage,
            plan_coverage_status=plan_status,
        )
        findings = _filter_findings(review.get("findings") or (), parameters.get("filters"))
        findings.sort(key=_finding_sort_key)
        requested_limit = _finding_limit(parameters.get("filters"))
        limit = min(requested_limit, MAX_FINDING_CARDS)
        offset = _finding_offset(parameters.get("filters"))
        page_findings = findings[offset:offset + limit]
        catalog = drawing_catalog(compiler_outputs_dir)
        cards = [_finding_card(item, catalog) for item in page_findings]
        next_offset = offset + len(page_findings)
        if next_offset >= len(findings):
            next_offset = None
        warnings.extend(page_limit_warnings(
            requested_limit, MAX_FINDING_CARDS, field="filters.limit",
            more=f"继续翻页请用 filters.offset = {next_offset}。" if next_offset is not None else "",
        ))
        coverage_details = bool((parameters.get("coverage") or {}).get("include_details", False))
        data = {
            "schema_version": review.get("schema_version"),
            "governance": review.get("governance"),
            "decision_policy": "model_final_over_drawing_ground_truth",
            "inbox_entry_id": inbox_entry_id,
            "findings": cards,
            "summary_counts": _summary_counts(findings),
            "source_counts": {
                "plan_params": len(plan_claims),
                "drawing_candidates": len(drawing_candidates),
                "drawing_coverage": len(drawing_coverage),
            },
            "page": {
                "offset": offset,
                "limit": limit,
                "returned": len(cards),
                "next_offset": next_offset,
            },
            "coverage": (
                {
                    "plan_status": plan_status,
                    "plan_ground_status": ground_plan_status,
                    "drawing": [
                        _coverage_detail(row)
                        for row in drawing_coverage[:MAX_COVERAGE_DETAILS]
                    ],
                    "drawing_record_count": len(drawing_coverage),
                    "drawing_details_truncated": len(drawing_coverage) > MAX_COVERAGE_DETAILS,
                }
                if coverage_details
                else {
                    "plan_status": plan_status,
                    "plan_ground_status": ground_plan_status,
                    "drawing_record_count": len(drawing_coverage),
                }
            ),
        }
        refs = empty_refs()
        refs["facts"] = list(dict.fromkeys(
            str(row.get("record_id") or "")
            for row in (
                *documents,
                *_visible_source_rows(
                    page_findings,
                    (*plan_rows, *plan_claim_rows),
                    candidate_rows,
                ),
                *coverage_rows[:MAX_COVERAGE_DETAILS],
                *plan_coverage_rows[:MAX_COVERAGE_DETAILS],
            )
            if str(row.get("record_id") or "")
        ))
        summary = _summary_text(findings, len(cards), offset)
        if not findings:
            return prepend_hints(wrap_empty(
                CAPABILITY_ID,
                summary,
                data,
                refs=refs,
                warnings=warnings,
                recovery_hint=(
                    "查看 coverage 与 source_counts；没有发现不等于已证明全部一致。"
                ),
            ), more_hints)
        if not cards:
            return prepend_hints(wrap_empty(
                CAPABILITY_ID, summary, data, total=len(findings), refs=refs, warnings=warnings,
            ), more_hints)
        if next_offset is not None:
            return prepend_hints(wrap_truncated(
                CAPABILITY_ID,
                summary,
                data,
                counts=empty_counts(
                    total=len(findings), returned=len(cards), truncated=True,
                ),
                refs=refs,
                warnings=warnings,
                page={
                    "page": (offset // limit) + 1,
                    "limit": limit,
                    "next": next_offset,
                },
            ), more_hints)
        return prepend_hints(wrap_ok(
            CAPABILITY_ID,
            summary,
            data,
            counts=empty_counts(
                total=len(findings), returned=len(cards), truncated=False,
            ),
            refs=refs,
            warnings=warnings,
        ), more_hints)

    execute_full_plan_review.capability_id = CAPABILITY_ID
    execute_full_plan_review.enabled = True
    execute_full_plan_review.read_only = True
    execute_full_plan_review.deterministic = True
    return execute_full_plan_review


def _validate_parameters(parameters: Mapping[str, Any]) -> dict[str, Any] | None:
    unknown = sorted(set(parameters) - ALLOWED_PARAMETERS)
    if unknown:
        return wrap_error(
            CAPABILITY_ID,
            "invalid_args",
            f"只允许 inbox_entry_id、{DRAWING_IDS_FIELD}、filters 和 coverage；不得传文件路径或图纸参数。",
            details={"unknown": unknown, "allowed": sorted(ALLOWED_PARAMETERS)},
        )
    entry_id = parameters.get("inbox_entry_id")
    if not isinstance(entry_id, str) or not entry_id.strip():
        return wrap_error(
            CAPABILITY_ID,
            "invalid_args",
            "缺少已入库方案的 inbox_entry_id。",
            details={"field": "inbox_entry_id"},
        )
    filters = parameters.get("filters")
    if filters is not None and not isinstance(filters, Mapping):
        return wrap_error(CAPABILITY_ID, "invalid_args", "filters 必须是对象。")
    if isinstance(filters, Mapping):
        allowed = {
            "classifications", "priorities", "needs_model_review",
            "properties", "limit", "offset",
        }
        unknown_filters = sorted(set(filters) - allowed)
        if unknown_filters:
            return wrap_error(
                CAPABILITY_ID, "invalid_args", "filters 包含未知字段。",
                details={"unknown": unknown_filters, "allowed": sorted(allowed)},
            )
        error = _validate_closed_list(filters.get("classifications"), FINDING_CLASSES, "classifications")
        if error is not None:
            return error
        error = _validate_closed_list(filters.get("priorities"), PRIORITIES, "priorities")
        if error is not None:
            return error
        if filters.get("properties") is not None and not _is_string_list(filters.get("properties")):
            return wrap_error(CAPABILITY_ID, "invalid_args", "filters.properties 必须是字符串数组。")
        if filters.get("needs_model_review") is not None and not isinstance(
            filters.get("needs_model_review"), bool
        ):
            return wrap_error(CAPABILITY_ID, "invalid_args", "needs_model_review 必须是布尔值。")
        try:
            limit = int(filters.get("limit") or MAX_FINDING_CARDS)
        except (TypeError, ValueError):
            return wrap_error(CAPABILITY_ID, "invalid_args", "filters.limit 必须是正整数。")
        if limit < 1:
            return wrap_error(
                CAPABILITY_ID, "invalid_args",
                f"filters.limit 必须是正整数（每页最多 {MAX_FINDING_CARDS}）。",
            )
        try:
            offset = int(filters.get("offset") or 0)
        except (TypeError, ValueError):
            return wrap_error(CAPABILITY_ID, "invalid_args", "filters.offset 必须是非负整数。")
        if offset < 0:
            return wrap_error(CAPABILITY_ID, "invalid_args", "filters.offset 必须是非负整数。")
    coverage = parameters.get("coverage")
    if coverage is not None and not isinstance(coverage, Mapping):
        return wrap_error(CAPABILITY_ID, "invalid_args", "coverage 必须是对象。")
    if isinstance(coverage, Mapping):
        allowed = {"plan_status", "include_details"}
        unknown_coverage = sorted(set(coverage) - allowed)
        if unknown_coverage:
            return wrap_error(
                CAPABILITY_ID, "invalid_args", "coverage 包含未知字段。",
                details={"unknown": unknown_coverage, "allowed": sorted(allowed)},
            )
        status = str(coverage.get("plan_status") or "").strip()
        if status and status not in PLAN_COVERAGE_STATUSES:
            return wrap_error(
                CAPABILITY_ID, "invalid_args", "coverage.plan_status 只能是 complete 或 partial。",
            )
        if coverage.get("include_details") is not None and not isinstance(
            coverage.get("include_details"), bool
        ):
            return wrap_error(CAPABILITY_ID, "invalid_args", "include_details 必须是布尔值。")
    return None


def _validate_closed_list(raw: Any, closed: Sequence[str], field: str) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not _is_string_list(raw):
        return wrap_error(CAPABILITY_ID, "invalid_args", f"filters.{field} 必须是字符串数组。")
    unknown = sorted({str(item).strip() for item in raw} - set(closed))
    if unknown:
        return wrap_error(
            CAPABILITY_ID,
            "invalid_args",
            f"filters.{field} 超出闭集。",
            details={"unknown": unknown, "closed_set": sorted(closed)},
        )
    return None


def _is_string_list(value: Any) -> bool:
    return isinstance(value, (list, tuple)) and all(
        isinstance(item, str) and item.strip() for item in value
    )


def _source_drawing(source: Mapping[str, Any]) -> str:
    """The id a candidate names its drawing by: the drawing number on its card, else its sheet ref."""

    return str(source.get("drawing_number") or source.get("drawing_id") or "").strip()


def _candidate_drawings(candidates: Sequence[Mapping[str, Any]]) -> list[tuple[str, str, str]]:
    """``(drawing, title-block number, "")`` of the drawings the candidates were read from."""

    found: dict[str, tuple[str, str, str]] = {}
    for candidate in candidates:
        source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
        locator = source.get("locator") if isinstance(source.get("locator"), Mapping) else {}
        drawing = _source_drawing(source)
        if drawing and drawing.upper() not in found:
            found[drawing.upper()] = (drawing, str(locator.get("title_block_drawing_number") or ""), "")
    return list(found.values())


def _coverage_drawing(coverage: Mapping[str, Any]) -> str:
    return str(coverage.get("drawing_id") or "")


def _cross_row_drawing(row: Mapping[str, Any]) -> str:
    """The drawing of the member a cross-sheet value fact is for."""

    subject = _value(row).get("subject")
    return str(subject.get("drawing_id") or "") if isinstance(subject, Mapping) else ""


def _item_drawing(item: Mapping[str, Any]) -> str:
    if "card" in item:
        return str(item.get("member_drawing") or "")
    source = item.get("source") if isinstance(item.get("source"), Mapping) else {}
    return _source_drawing(source)


def _drawing_groups(
    drawings: DrawingScope, sequence: Sequence[Mapping[str, Any]], page_rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Per named drawing: how many cards the filters keep on it and how many are on this page."""

    groups = []
    for drawing, row in zip(drawings.ids, drawings.rows()):
        groups.append({
            **row,
            "cards": sum(1 for item in sequence if drawings.resolve(_item_drawing(item)) == drawing),
            "on_this_page": sum(1 for item in page_rows if drawings.resolve(_item_drawing(item)) == drawing),
        })
    return groups


def _wanted_drawings(
    tokens: Sequence[str],
    catalog: Mapping[str, DrawingInfo],
    candidates: Sequence[Mapping[str, Any]],
) -> tuple[set[str], list[str]]:
    """The upper-cased candidate drawings drawing_ids names, and the tokens naming none.

    A token is a drawing id (any case, ``drawing:`` optional) or a formal
    number (``06/33`` = ``6/33``); formal numbers are looked up in the drawing
    catalog and in the candidates' title-block numbers (or drawing numbers that
    are formal already), as the catalog may be missing or may not know every
    drawing's number.
    """

    known: set[str] = set()
    by_number: dict[str, set[str]] = {}
    for candidate in candidates:
        source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
        locator = source.get("locator") if isinstance(source.get("locator"), Mapping) else {}
        drawing = _source_drawing(source).upper()
        if not drawing:
            continue
        known.add(drawing)
        for number in {formal_number_key(locator.get("title_block_drawing_number")), formal_number_key(drawing)}:
            if number:
                by_number.setdefault(number, set()).add(drawing)
    wanted: set[str] = set()
    unknown: list[str] = []
    for token in tokens:
        text = str(token).strip()
        resolved = resolve_drawing_id(catalog, text)
        named = {text.removeprefix("drawing:").strip().upper()}
        named |= by_number.get(formal_number_key(text), set())
        if resolved:
            named.add(resolved.upper())
        elif not named & known:
            unknown.append(text)
        wanted |= named
    return wanted, unknown


def _catalog_number(catalog: Mapping[str, DrawingInfo] | None, drawing: Any) -> str:
    resolved = resolve_drawing_id(catalog or {}, drawing)
    return catalog[resolved].number if catalog and resolved else ""


def _note_topics(properties: set[str]) -> tuple[str, ...]:
    """The topics of the requested properties, in NOTE_TOPICS order."""

    wanted = {topic for item in properties for topic in PROPERTY_NOTE_TOPICS.get(item, ())}
    return tuple(topic for topic in ALL_NOTE_TOPICS if topic in wanted)


def _ranked_notes(
    notes: Sequence[dict[str, Any]],
    topics: Sequence[str],
    catalog: Mapping[str, DrawingInfo] | None,
    *,
    unmatched: bool = False,
) -> list[dict[str, Any]]:
    """The notes of ``topics``, each once: the topics take turns, and within a topic its words
    do; the notes naming a word come in sheet order (01/33 before 04/33), then CAD handle.
    ``unmatched`` appends the notes of no topic, in the same order."""

    ordered = sorted(notes, key=lambda item: _note_place(item, catalog))
    texts = [_note_text(item) for item in ordered]
    words = dict(NOTE_TOPICS)
    picked = _take_turns([
        _take_turns([[place for place, text in enumerate(texts) if word in text] for word in words[topic]])
        for topic in topics
    ])
    if unmatched:
        chosen = set(picked)
        picked.extend(place for place in range(len(ordered)) if place not in chosen)
    return [ordered[place] for place in picked]


def _take_turns(queues: Sequence[Sequence[int]]) -> list[int]:
    """The items of ``queues`` in turns, each queue giving its next item not yet taken."""

    taken: list[int] = []
    seen: set[int] = set()
    heads = [0] * len(queues)
    moved = True
    while moved:
        moved = False
        for slot, queue in enumerate(queues):
            while heads[slot] < len(queue) and queue[heads[slot]] in seen:
                heads[slot] += 1
            if heads[slot] < len(queue):
                seen.add(queue[heads[slot]])
                taken.append(queue[heads[slot]])
                heads[slot] += 1
                moved = True
    return taken


def _note_place(
    candidate: Mapping[str, Any], catalog: Mapping[str, DrawingInfo] | None,
) -> tuple[int, str, int, str]:
    """Sheet number (drawings without one last), drawing, CAD handle."""

    source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
    locator = source.get("locator") if isinstance(source.get("locator"), Mapping) else {}
    number = formal_number_key(locator.get("title_block_drawing_number")) or formal_number_key(
        _catalog_number(catalog, source.get("drawing_number")),
    )
    handle = str(source.get("handle") or "")
    return (
        int(number.split("/", 1)[0]) if number else 1 << 30,
        _source_drawing(source).upper(),
        int(handle, 16) if handle and set(handle) <= _HEX_DIGITS else 1 << 62,
        str(candidate.get("candidate_id") or ""),
    )


def _note_text(candidate: Mapping[str, Any]) -> str:
    source = candidate.get("source") if isinstance(candidate.get("source"), Mapping) else {}
    locator = source.get("locator") if isinstance(source.get("locator"), Mapping) else {}
    return f"{candidate.get('raw_text') or ''}\n{locator.get('clause_text') or ''}"


def _evidence_order(item: Mapping[str, Any], note_rank: Mapping[int, int]) -> tuple[str, str, int, str]:
    """Cards by property and object class; named general notes in ``note_rank`` order."""

    if item.get("property") == GENERAL_NOTE_PROPERTY:
        return GENERAL_NOTE_PROPERTY, "", note_rank.get(id(item), 0), ""
    subject = item.get("subject") if isinstance(item.get("subject"), Mapping) else {}
    return (
        str(item.get("property") or ""), str(subject.get("object_class") or ""), 0,
        str(item.get("candidate_id") or ""),
    )


def _with_related_notes(main: list[dict[str, Any]], notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pages of MAX_EVIDENCE_CARDS: ``main`` cards, then up to RELATED_NOTES_PER_PAGE of ``notes``
    (a page with fewer notes takes more cards, so every page of the default size ends with its
    notes); the notes left when ``main`` runs out follow it."""

    merged: list[dict[str, Any]] = []
    taken_main = taken_notes = 0
    while taken_main < len(main):
        page_notes = min(RELATED_NOTES_PER_PAGE, len(notes) - taken_notes)
        page_main = MAX_EVIDENCE_CARDS - page_notes
        merged.extend(main[taken_main:taken_main + page_main])
        merged.extend(notes[taken_notes:taken_notes + page_notes])
        taken_main += page_main
        taken_notes += page_notes
    merged.extend(notes[taken_notes:])
    return merged


def _withheld_notes_guide(count: int) -> str:
    return (
        f"另有通则 {count} 条与所选属性的主题无关，未返回：去掉 filters.properties 时带上所给图的全部通则，"
        f"filters.properties 只写 {GENERAL_NOTE_PROPERTY} 时只看通则；也可用 ground.search_text 按原文检索。"
    )


def _latest_many(index: Any, kinds: Sequence[str], scope: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for kind in kinds:
        rows.extend(_latest_facts(index, kind, scope))
    return rows


def _payload(record: Mapping[str, Any]) -> dict[str, Any]:
    value = _value(record)
    for key in ("candidate", "coverage"):
        nested = value.get(key)
        if isinstance(nested, Mapping):
            return dict(nested)
    return value


def _publication_is_active(record: Mapping[str, Any]) -> bool:
    """Legacy facts are active; an explicit withdrawal is never review evidence."""

    return str(_value(record).get("publication_status") or "active") != "withdrawn"


def _plan_param_claim(record: Mapping[str, Any]) -> dict[str, Any]:
    value = _value(record)
    quote = str(value.get("quote") or value.get("text") or value.get("value_raw") or "").strip()
    if not quote:
        quote = f"{value.get('member_id_norm') or '结构对象'} {value.get('param_type') or '参数'}"
    member_mark = str(value.get("member_id_norm") or "").strip() or None
    subject = _subject_from_text(quote, member_mark)
    scope = _scope_from_text(quote)
    if value.get("storey_id") and not scope.get("storey"):
        scope["storey"] = str(value.get("storey_id"))
    operator, modality = _operator_modality(quote)
    param_type = str(value.get("param_type") or "").strip()
    property_name = canonical_property(
        _PLAN_PARAM_PROPERTY.get(param_type, f"parameter.{param_type or 'unknown'}")
    )
    fact_ref = str(record.get("record_id") or "")
    source = make_source(
        source_refs=[fact_ref] if fact_ref else [],
        section=str(value.get("section_path") or "") or None,
        locator={
            "kind": "ground_plan_param",
            "fact_ref": fact_ref or None,
            "inbox_entry_id": value.get("inbox_entry_id"),
            "paragraph_id": value.get("paragraph_id"),
            "section_path": value.get("section_path"),
            "char_start": value.get("char_start"),
            "char_end": value.get("char_end"),
        },
    )
    return make_candidate(
        "plan_structure_claims",
        record_kind="claim",
        subject=subject,
        property_name=property_name,
        value=value.get("value_norm"),
        raw_text=quote,
        source=source,
        operator=operator,
        unit=record.get("unit") or value.get("unit"),
        scope=scope,
        modality=modality,
        confidence=float(value.get("confidence") or 0.0),
        unresolved=[] if member_mark else ["subject_binding"],
    ) | {"ground_fact_ref": fact_ref or None}


def _published_plan_claim(record: Mapping[str, Any]) -> dict[str, Any]:
    payload = _payload(record)
    if payload.get("schema_version") != CANDIDATE_SCHEMA_VERSION:
        raise ValueError(
            f"plan claim {record.get('record_id') or '<unknown>'} schema mismatch"
        )
    claim = dict(payload)
    validate_candidate(claim)
    if claim.get("source_role") != "scheme":
        raise ValueError("published plan claim does not have scheme authority")
    claim["ground_fact_ref"] = str(record.get("record_id") or "") or None
    original = str(claim.get("property") or "")
    canonical = canonical_property(original)
    if canonical != original:
        claim["source_property"] = original
        claim["property"] = canonical
    return claim


def _drawing_candidate(record: Mapping[str, Any]) -> dict[str, Any]:
    value = _value(record)
    payload = _payload(record)
    if payload.get("schema_version") != CANDIDATE_SCHEMA_VERSION:
        raise ValueError(
            f"drawing candidate {record.get('record_id') or '<unknown>'} schema mismatch"
        )
    candidate = dict(payload)
    if candidate.get("record_kind") == "claim" or candidate.get("extractor_id") == "plan_structure_claims":
        raise ValueError("scheme claim was published in a drawing candidate fact kind")
    validate_candidate(candidate)
    candidate["ground_fact_ref"] = str(record.get("record_id") or "") or None
    candidate["review_metadata"] = {
        "model_visible": bool(value.get("model_visible", True)),
        "decision_eligible": bool(value.get("decision_eligible", False)),
        "decision_eligibility_reasons": list(
            value.get("decision_eligibility_reasons") or ()
        ),
        "review_route": str(value.get("review_route") or "model_review_required"),
    }
    original = str(candidate.get("property") or "")
    canonical = canonical_property(original)
    if canonical != original:
        candidate["source_property"] = original
        candidate["property"] = canonical
    return candidate


def _cross_values(
    rows: Sequence[Mapping[str, Any]], catalog: Mapping[str, DrawingInfo] | None,
) -> list[dict[str, Any]]:
    """Active cross-sheet values as evidence entries, filtered and ordered with the candidates.

    One entry a reading: a note that gives every column of a level its grade is one card naming
    the member groups, with the ref of its first fact (each points at the same statements);
    ``card`` is what the page shows.
    """

    def number(drawing: Any) -> str:
        return _catalog_number(catalog, drawing) or str(drawing or "")

    readings: dict[str, dict[str, Any]] = {}
    for row in rows:
        value = _value(row)
        entry = cross_value_entry(value, number)
        if entry is None:
            continue
        reading = canonical_hash(entry)
        subject = value.get("subject") if isinstance(value.get("subject"), Mapping) else {}
        found = readings.setdefault(reading, {
            "property": canonical_property(str(value.get("property") or "")),
            "subject": {"object_class": _CROSS_OBJECT_CLASSES.get(str(subject.get("kind") or ""), "")},
            "review_metadata": {"review_route": "model_review_required", "decision_eligibility_reasons": [CROSS_SHEET_REASON]},
            "entry": entry,
            "subjects": set(),
            "refs": [],
            "drawing": str(subject.get("drawing_id") or ""),
        })
        found["refs"].append(str(row.get("record_id") or ""))
        found["subjects"].add(cross_value_subject(value, number))
    entries: list[dict[str, Any]] = []
    for reading, found in readings.items():
        subjects, refs = sorted(found["subjects"]), [ref for ref in found["refs"] if ref]
        card = {
            "kind": CROSS_SHEET_VALUE_KIND, **found["entry"], "decision_eligibility_reasons": [CROSS_SHEET_REASON],
            "subjects": subjects[:CROSS_SUBJECTS_LISTED],
        }
        if len(subjects) > CROSS_SUBJECTS_LISTED:
            card["subjects_total"] = len(subjects)
        card["fact_ref"] = refs[0] if refs else None
        if len(refs) > 1:
            card["fact_count"] = len(refs)
        entries.append({
            "candidate_id": f"cross:{subjects[0] if subjects else ''}:{reading}",
            "property": found["property"], "subject": found["subject"], "review_metadata": found["review_metadata"],
            "ground_fact_ref": card["fact_ref"], "card": card, "member_drawing": found["drawing"],
        })
    return entries


def _drawing_coverage(record: Mapping[str, Any]) -> dict[str, Any]:
    payload = _payload(record)
    if payload.get("schema_version") != COVERAGE_SCHEMA_VERSION:
        raise ValueError(
            f"drawing coverage {record.get('record_id') or '<unknown>'} schema mismatch"
        )
    status = str(payload.get("status") or "")
    if status not in {"complete", "partial", "unparsed", "not_applicable", "unsupported"}:
        raise ValueError("drawing coverage status is not closed")
    return dict(payload)


def _ground_plan_coverage_status(rows: Sequence[Mapping[str, Any]]) -> str:
    statuses = {str(_payload(row).get("status") or "").strip() for row in rows}
    return "complete" if statuses == {"complete"} else "partial"


def _effective_plan_coverage(requested: str, ground_status: str) -> str:
    if requested == "partial":
        return "partial"
    if requested == "complete" and ground_status == "complete":
        return "complete"
    return ground_status


def _filter_findings(
    findings: Sequence[Mapping[str, Any]], raw_filters: Any,
) -> list[dict[str, Any]]:
    filters = raw_filters if isinstance(raw_filters, Mapping) else {}
    classifications = set(filters.get("classifications") or ())
    priorities = set(filters.get("priorities") or ())
    properties = {canonical_property(item) for item in (filters.get("properties") or ())}
    model_filter = filters.get("needs_model_review")
    result: list[dict[str, Any]] = []
    for finding in findings:
        if classifications and finding.get("classification") not in classifications:
            continue
        if priorities and finding.get("priority") not in priorities:
            continue
        if properties and finding.get("property") not in properties:
            continue
        if model_filter is not None and bool(finding.get("needs_model_review")) != model_filter:
            continue
        result.append(dict(finding))
    return result


def _finding_limit(raw_filters: Any) -> int:
    filters = raw_filters if isinstance(raw_filters, Mapping) else {}
    return int(filters.get("limit") or MAX_FINDING_CARDS)


def _finding_offset(raw_filters: Any) -> int:
    filters = raw_filters if isinstance(raw_filters, Mapping) else {}
    return int(filters.get("offset") or 0)


def _finding_card(
    finding: Mapping[str, Any], catalog: Mapping[str, DrawingInfo] | None = None,
) -> dict[str, Any]:
    card = {
        key: finding.get(key)
        for key in (
            "finding_id",
            "classification",
            "priority",
            "property",
            "subject",
            "scope",
            "reason_codes",
            "needs_model_review",
            "governance",
        )
    }
    card["subject"] = _compact_json(card.get("subject"))
    card["scope"] = _compact_json(card.get("scope"))
    card["provisional_classification"] = card.get("classification")
    # The comparison engine only prepares and ranks evidence.  The product
    # model remains the final reviewer for every card, including cards for
    # which deterministic comparison found an exact value conflict.
    card["model_verdict_required"] = True
    card["plan_claim"] = _claim_card(finding.get("plan_claim"))
    card["drawing_fact"] = _drawing_card(finding.get("drawing_fact"), catalog)
    related = finding.get("related_plan_claims")
    if isinstance(related, Sequence) and not isinstance(related, (str, bytes)):
        own = (card["plan_claim"] or {}).get("fact_ref")
        others = [
            _related_claim(item) for item in related
            if isinstance(item, Mapping) and item.get("ground_fact_ref") != own
        ]
        card["related_plan_claim_count"] = len(others)
        card["related_plan_claims"] = others[:MAX_RELATED_PLAN_CLAIMS]
    related_drawings = finding.get("related_drawing_facts")
    if isinstance(related_drawings, Sequence) and not isinstance(
        related_drawings, (str, bytes)
    ):
        related_rows = [
            item for item in related_drawings if isinstance(item, Mapping)
        ]
        card["related_drawing_count"] = len(related_rows)
        card["related_drawing_fact_refs"] = [
            str(item.get("ground_fact_ref") or "")
            for item in related_rows if str(item.get("ground_fact_ref") or "")
        ][:20]
        card["related_drawing_candidate_ids"] = [
            str(item.get("candidate_id") or "")
            for item in related_rows if str(item.get("candidate_id") or "")
        ][:20]
    if isinstance(finding.get("quantification"), Mapping):
        card["quantification"] = dict(finding["quantification"])
    return _pruned(card)


def _statement(raw: Mapping[str, Any]) -> dict[str, Any]:
    """What a candidate states: property, subject, scope, value and its source text."""

    text = str(raw.get("raw_text") or "")
    card = {
        "fact_ref": raw.get("ground_fact_ref"),
        "property": raw.get("property"),
        "subject": _compact_json(raw.get("subject") or {}),
        "scope": _compact_json(raw.get("scope") or {}),
        "operator": raw.get("operator"),
        "value": _compact_json(raw.get("value")),
        "unit": raw.get("unit"),
        "modality": raw.get("modality"),
        "raw_text": text[:RAW_TEXT_MAX],
    }
    if len(text) > RAW_TEXT_MAX:
        card["raw_text_clipped"] = True
    return card


def _drawing_card(
    raw: Any, catalog: Mapping[str, DrawingInfo] | None = None,
) -> dict[str, Any] | None:
    """A drawing candidate as the model reads it, empty fields dropped.

    The source keeps what the model cites or copies into a finding: the drawing
    number and title and the CAD handle. Boxes are resolved server-side from
    fact_ref, and the locator's ids and spans have no reader on the model side;
    from it the card keeps only the clause the fact was read from (when
    raw_text is a larger block) and the title-block number (when the drawing
    number is an internal frame id; from ``catalog`` when the locator has none).
    """

    if not isinstance(raw, Mapping):
        return None
    source = raw.get("source") if isinstance(raw.get("source"), Mapping) else {}
    locator = source.get("locator") if isinstance(source.get("locator"), Mapping) else {}
    card = _statement(raw)
    clause = str(locator.get("clause_text") or "").strip()
    if clause and clause != card["raw_text"]:
        card["clause_text"] = clause[:RAW_TEXT_MAX]
        if len(clause) > RAW_TEXT_MAX:
            card["clause_text_clipped"] = True
    card["confidence"] = raw.get("confidence")
    card["unresolved"] = list(raw.get("unresolved") or ())
    # A collision leaves the record resolved and confident, so this is the only
    # field that tells such a card apart from a decision-eligible one.
    metadata = raw.get("review_metadata") if isinstance(raw.get("review_metadata"), Mapping) else {}
    card["decision_eligibility_reasons"] = list(metadata.get("decision_eligibility_reasons") or ())
    drawing_number = _formal_drawing_number(source.get("drawing_number"))
    formal = _formal_drawing_number(locator.get("title_block_drawing_number")) or _catalog_number(
        catalog, source.get("drawing_number"),
    )
    card["source"] = {
        "drawing_number": drawing_number,
        "formal_drawing_number": formal if formal != drawing_number else None,
        "drawing_title": source.get("drawing_title"),
        "handle": source.get("handle"),
    }
    return _pruned(card)


def _claim_card(raw: Any) -> dict[str, Any] | None:
    """A scheme claim cut to the claim itself and the paragraph it was read from.

    Subject and scope are left to the finding card, which takes them from the
    plan claim (full_audit._finding).
    """

    if not isinstance(raw, Mapping):
        return None
    source = raw.get("source") if isinstance(raw.get("source"), Mapping) else {}
    locator = source.get("locator") if isinstance(source.get("locator"), Mapping) else {}
    card = _statement(raw)
    card.pop("subject")
    card.pop("scope")
    if raw.get("value") in (raw.get("raw_text"), {"text": raw.get("raw_text")}):
        card["value"] = None
    card["paragraph_id"] = locator.get("paragraph_id")
    card["section_path"] = locator.get("section_path") or source.get("section")
    return _pruned(card)


def _related_claim(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Where to read another scheme claim: its Ground ref and its paragraph."""

    source = raw.get("source") if isinstance(raw.get("source"), Mapping) else {}
    locator = source.get("locator") if isinstance(source.get("locator"), Mapping) else {}
    return _pruned({
        "fact_ref": raw.get("ground_fact_ref"),
        "paragraph_id": locator.get("paragraph_id"),
    })


def _coverage_detail(row: Mapping[str, Any]) -> dict[str, Any]:
    """One drawing-coverage record cut to what it covers, its status and counts.

    The full record carries every source ref it was built from (up to ~0.9 MB
    each on real drawings); those stay in Ground.
    """

    return _pruned({
        key: row.get(key)
        for key in (
            "extractor_id", "drawing_id", "region_id", "status",
            "candidate_count", "unresolved_count",
        )
    })


def _pruned(value: Any) -> Any:
    """``value`` without null, empty-string, empty-list or empty-object members, at any depth."""

    if isinstance(value, Mapping):
        kept = {str(key): _pruned(child) for key, child in value.items()}
        return {key: child for key, child in kept.items() if not _is_empty(child)}
    if isinstance(value, list):
        return [_pruned(child) for child in value]
    return value


def _is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, (str, list, dict)) and not value)


def _formal_drawing_number(raw: Any) -> str:
    value = str(raw or "").strip()
    parts = value.split("/", 1)
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return value
    current, total = parts
    width = max(2, len(total))
    return f"{int(current):0{width}d}/{int(total):0{width}d}"


def _compact_json(value: Any, *, depth: int = 0) -> Any:
    """Bound one visible card without changing values used by the review."""

    if depth >= 4:
        return {"truncated": True, "type": type(value).__name__}
    if isinstance(value, Mapping):
        items = list(value.items())
        result = {
            str(key): _compact_json(child, depth=depth + 1)
            for key, child in items[:20]
        }
        if len(items) > 20:
            result["_omitted_key_count"] = len(items) - 20
        return result
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        items = list(value)
        result = [_compact_json(child, depth=depth + 1) for child in items[:20]]
        if len(items) > 20:
            result.append({"_omitted_item_count": len(items) - 20})
        return result
    if isinstance(value, str) and len(value) > 500:
        return value[:499] + "…"
    return value


def _visible_source_rows(
    findings: Sequence[Mapping[str, Any]],
    plan_rows: Sequence[Mapping[str, Any]],
    candidate_rows: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    wanted: set[str] = set()
    for finding in findings:
        for key in ("plan_claim", "drawing_fact"):
            candidate = finding.get(key)
            if isinstance(candidate, Mapping) and candidate.get("ground_fact_ref"):
                wanted.add(str(candidate["ground_fact_ref"]))
    return [
        row for row in (*plan_rows, *candidate_rows)
        if str(row.get("record_id") or "") in wanted
    ]


def _finding_sort_key(finding: Mapping[str, Any]) -> tuple[int, str, str]:
    return (
        {"P0": 0, "P1": 1, "insufficient": 2}.get(str(finding.get("priority") or ""), 3),
        str(finding.get("classification") or ""),
        str(finding.get("finding_id") or ""),
    )


def _summary_counts(findings: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    classifications = {name: 0 for name in sorted(FINDING_CLASSES)}
    priorities = {name: 0 for name in ("P0", "P1", "insufficient")}
    for item in findings:
        classification = str(item.get("classification") or "")
        priority = str(item.get("priority") or "")
        if classification in classifications:
            classifications[classification] += 1
        if priority in priorities:
            priorities[priority] += 1
    return {
        "total": len(findings),
        "classifications": classifications,
        "priorities": priorities,
        "model_review": sum(1 for item in findings if item.get("needs_model_review")),
    }


def _summary_text(findings: Sequence[Mapping[str, Any]], returned: int, offset: int) -> str:
    counts = _summary_counts(findings)
    kinds = counts["classifications"]
    page = (
        f"filters.offset {offset} 已超出末尾，本轮没有内容。"
        if findings and not returned
        else f"本轮返回 {returned} 条。"
    )
    return (
        f"以图纸事实审查方案：共 {len(findings)} 条，直接冲突 "
        f"{kinds['direct_conflict']}，方案缺失 {kinds['missing_in_plan']}，"
        f"范围待核 {kinds['scope_mismatch']}，模型复核 {counts['model_review']}；"
        + page
    )


__all__ = [
    "CAPABILITY_ID",
    "DRAWING_EVIDENCE_CAPABILITY_ID",
    "DRAWING_CANDIDATE_FACT_KINDS",
    "DRAWING_COVERAGE_FACT_KINDS",
    "PLAN_COVERAGE_FACT_KINDS",
    "PLAN_CLAIM_FACT_KINDS",
    "make_full_plan_review_executor",
    "make_drawing_evidence_executor",
    "review_executors",
]
