"""``extract.beam_extractor``: the beams of beam-plan drawings, one item per span, read by rule.

The runtime beam reader (``cdm_ir.scene3d.sources.beams`` over ``readers/beam_plan``) pairs each
pingfa mark with the beam lines it names and cuts them into spans at the supports. Each span is
answered with its mark and index, its section b×h and where that was written (the concentrated
mark, an in-situ note, a beam table), where it lies on the axis grid (both ends), the top and
bottom levels (the view's level plus the written difference), what each end rests on, the
handles that ``review.findings.record`` boxes and, for a located span, the id of its 3D
component. A beam the reader could not place or read fully says why. The double-line beam bands
of the compiler are not used. Read only: nothing is written to Ground, no model is called.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from jsonschema import Draft202012Validator

from cdm_ir.capabilities import reader_tools as rt
from cdm_ir.capabilities.drawing_scope import (
    DRAWING_IDS_FIELD,
    DRAWING_IDS_MAX,
    DrawingScope,
    DrawingScopeError,
    drawing_ids_property,
    elsewhere_hints,
    elsewhere_warning,
    in_parallel,
    prepend_hints,
    resolve_drawing_scope,
    scope_error,
    shared_page,
)
from cdm_ir.capabilities.envelope import envelope_output_schema, wrap_empty, wrap_error
from cdm_ir.capabilities.models import SCOPE_FIELDS, CapabilitySpec
from cdm_ir.capabilities.paging import page_policy
from cdm_ir.capabilities.review_findings_tools import schema_error
from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort
from cdm_ir.review.evidence_boxes import drawing_catalog

CAPABILITY_ID = "extract.beam_extractor"
VERSION = "1.0.0"
BEAM_VIEW_TYPES = frozenset({"beam_plan", "beam_slab_plan"})
MARK_MAX = 40

INPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": [DRAWING_IDS_FIELD],
    "properties": {
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"要读的梁平面图（梁配筋图/梁平法施工图），必填，1～{DRAWING_IDS_MAX} 张：写 ui.catalog.sheets 的 drawing_id，"
            "标题栏图号（如 03/12）也认；多张图按图分组返回"
        ),
        "mark": {
            "type": "string", "minLength": 1, "maxLength": MARK_MAX,
            "description": "梁号（如 KL3、L12），按规范化编号精确匹配（KL1 不匹配 KL10）",
        },
        "page": {"type": "integer", "minimum": 1},
        "limit": {
            "type": "integer", "minimum": 1,
            "description": f"每页默认 {rt.PAGE_LIMIT_DEFAULT} 条、最多 {rt.PAGE_LIMIT_MAX} 条，超出按 {rt.PAGE_LIMIT_MAX} 返回",
        },
    },
}
DATA_PROPERTIES: dict[str, Any] = {
    DRAWING_IDS_FIELD: {"type": "array"},
    "drawing_id": {"type": "string"},
    "formal_number": {"type": "string"},
    "level": {"type": ["object", "null"]},
    "counts": {"type": "object"},
    "groups": {"type": "array"},
    "items": {"type": "array"},
}
PURPOSE = (
    "按规则逐跨读梁平面图上的梁（不调模型，只读）：每跨一条，给梁号与第几跨、截面 b×h 及出处、两端轴网位置"
    "（如 2+400/C-90）、梁顶/梁底标高及出处、两端支座、跨长、未读全的原因，以及可作审查证据的 drawing_id 与 handles、"
    f"3D 构件 component_id。mark 按梁号筛选；每页默认 {rt.PAGE_LIMIT_DEFAULT}、最多 {rt.PAGE_LIMIT_MAX} 条，翻页用 page。"
    "配筋原文用 extract.pingfa_beam_mark。"
)

_VALIDATOR = Draft202012Validator(INPUT_SCHEMA)
_SECTION_FROM = {
    "concentrated": "集中标注",
    "same_mark_on_view": "同图同号梁的集中标注",
    "beam_table": "梁表",
    "in_situ": "原位标注",
}
_END = {"column": "柱", "wall": "墙", "beam": "梁", "free": "悬挑端"}
_STATUS = {"resolved": "跨数齐全", "partial": "跨未读全", "unplaced": "未落位"}
_ISSUES = {
    "view_not_registered": "视图未对齐到统一轴网，给不出位置",
    "view_not_in_unified_frame": "视图在独立坐标系（附图），未与主轴网对齐",
    "end_outside_registered_patch": "跨端点超出已对齐的图面范围",
    "span_crosses_break_line": "跨越折断线，未落位",
    "beam_top_unresolved": "梁顶标高未解（本层标高未定）",
    "beam_depth_unresolved": "梁高未写，梁底标高未解",
    "section_not_written": "截面未写",
    "section_unresolved": "截面未解",
    "same_mark_sections_disagree": "同号梁的截面写法不一致",
    "drawn_width_differs_from_section": "画出的梁宽与注写 b 不一致",
    "width_varies_in_span": "跨内画宽有变化",
    "fewer_spans_than_written": "找到的跨数少于注写跨数",
    "span_count_not_written": "平法未写跨数",
    "span_extent_ambiguous": "跨的起止不确定",
    "leader_end_not_on_paired_beam_lines": "引线端没落在梁的双线上",
    "no_leader_or_adjacent_beam": "注写既无引线也不贴梁",
    "anchor_not_on_paired_beam_lines": "注写定位点不在梁双线上",
    "no_beam_line_work": "图上没有梁线",
    "one_edge_drawn": "只画了一条边线",
    "end_gap_closed": "梁线端头离支座留有小缺口，按接到支座读",
    "beyond_marked_spans": "超出注写跨数",
    "view_axis_labels_differ_from_frame": "本图轴号与统一轴网写法不同（已按位置对齐）",
    "unit_unresolved": "比例未解，未读",
}
_ISSUE_PREFIXES = {
    "note_level_contradicts_title:": "本图说明标高与图名不符：",
    "pingfa_mark_differs:": "平法解析的编号不同：",
    "sections_disagree:": "同号梁截面不一致：",
}
_VIEW_STATUS = {
    "read": "已读",
    "unit_unresolved": "比例未解，未读",
    "no_beam_line_work": "图上没有梁线，未读",
}


def beam_extractor_spec() -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=CAPABILITY_ID,
        version=VERSION,
        category="deterministic_extract",
        discipline="structure",
        purpose=PURPOSE,
        input_schema=INPUT_SCHEMA,
        output_schema=envelope_output_schema(DATA_PROPERTIES),
        scopes=tuple(sorted(SCOPE_FIELDS)),
        prerequisites=(),
        consumes=("catalog_source",),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=90,
        validators=("input_schema", "output_schema"),
        invalidation=("capability", "schema"),
        failure_modes=("invalid_input", "not_found", "precondition_missing"),
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=page_policy(rt.PAGE_LIMIT_MAX),
    )


def read_beams(port: Any, drawing_id: str) -> Any:
    """The beam reader's cards of one drawing (cached per sheet set)."""

    from cdm_ir.capabilities.skeleton_tools import project_set
    from cdm_ir.scene3d.sources import beams

    def build() -> Any:
        return beams.read({"sheet_port": port, "skeleton": project_set(port).skeleton, "drawing_ids": [drawing_id]})

    return rt.cached(port, f"beams:{drawing_id}", build)


def beam_drawings(skeleton: Any) -> list[tuple[str, str]]:
    """(drawing id, formal number) of every drawing with a beam-plan view, in set order."""

    found: dict[str, str] = {}
    for registration in skeleton.registrations:
        if registration.view_type in BEAM_VIEW_TYPES:
            found.setdefault(registration.drawing_id, registration.formal_number or "")
    return list(found.items())


def span_item(card: Mapping[str, Any], skeleton: Any) -> dict[str, Any]:
    """One span card of the beam reader as the tool's item."""

    plan = card.get("plan") or {}
    vertical = card.get("vertical") or {}
    source = card.get("source") or {}
    cited = source.get("handles") or {}
    span = card.get("span") or {}
    item: dict[str, Any] = {"mark": card.get("mark")}
    if span.get("index") is not None:
        count = span.get("count")
        item["span"] = f"{span['index'] + 1}/{count}" if count else f"{span['index'] + 1}"
    section = card.get("section_mm")
    if section:
        item["section_mm"] = list(section)
        item["section_from"] = _SECTION_FROM.get(str(card.get("section_basis")), card.get("section_basis"))
    top = vertical.get("top") or {}
    bottom = vertical.get("bottom") or {}
    if top.get("value_m") is not None:
        item["top_m"] = top["value_m"]
    if bottom.get("value_m") is not None:
        item["bottom_m"] = bottom["value_m"]
    item["top_from"] = _top_from(top, vertical)
    if plan.get("status") == "located":
        frame = plan.get("frame_id") or rt.MAIN_FRAME
        item["grid"] = rt.drop_empty({
            "from": rt.grid_text(skeleton, frame, plan.get("start_mm")),
            "to": rt.grid_text(skeleton, frame, plan.get("end_mm")),
        }) or None
    elif plan.get("status"):
        item["unlocated"] = _unlocated(str(plan.get("reason") or plan.get("status")))
    if plan.get("length_mm") is not None:
        item["length_mm"] = round(float(plan["length_mm"]))
    ends = plan.get("ends") or {}
    if ends:
        item["supports"] = f"{_END.get(ends.get('start'), ends.get('start') or '?')}—{_END.get(ends.get('end'), ends.get('end') or '?')}"
    item["status"] = _STATUS.get(str(card.get("status")), card.get("status"))
    issues = [_issue(code) for code in card.get("issues") or () if not str(code).startswith("view_in_frame")]
    if issues:
        item["issues"] = list(dict.fromkeys(issues))
    if source.get("annotation_text"):
        item["annotation"] = str(source["annotation_text"]).split(" | ", 1)[0][:60]
    drawing = (source.get("drawing_ids") or [None])[0]
    found = rt.evidence(
        drawing, cited.get("mark"), cited.get("span_section"), cited.get("section"), cited.get("edges"), cited.get("level"),
    )
    item["evidence"] = [found] if found else None
    if plan.get("status") == "located":
        item["component_id"] = rt.scene_id("beam", card.get("component_id"))
    return rt.drop_empty(item)


def _top_from(top: Mapping[str, Any], vertical: Mapping[str, Any]) -> str:
    if top.get("status") != "resolved":
        reason = str(top.get("reason") or vertical.get("reason") or "")
        if reason == "section_unresolved":
            return "梁高未写，按注写梁底标高推不出梁顶"
        return f"未解：{_level_reason(reason)}"
    basis = str(top.get("offset_basis") or "")
    offset = top.get("offset_mm") or 0
    if basis == "span_note_top":
        return "此跨注写梁顶标高"
    if basis == "span_note_bottom":
        return "此跨注写梁底标高，梁顶=梁底+h"
    if basis == "concentrated" and offset:
        return f"本层标高{offset / 1000:+.3f}（集中标注高差）"
    if basis == "in_situ" and offset:
        return f"本层标高{offset / 1000:+.3f}（原位注写高差）"
    return "本层标高，未注高差"


def _level_reason(reason: str) -> str:
    if reason.startswith("view_title_level_"):
        return "本图图名的标高不是单一值"
    if reason.startswith("view_level_"):
        return "本图图名标高没有数值"
    if reason == "no_span":
        return "没找到这道梁的跨"
    return reason or "未说明"


def _unlocated(reason: str) -> str:
    code = reason.partition(":")[0]
    if code == "view_in_frame":
        return "视图在独立坐标系（附图），未与主轴网对齐，给不出轴网位置"
    if code.startswith("view_"):
        return f"视图未对齐到统一轴网（{code.removeprefix('view_')}），给不出轴网位置"
    return _issue(code)


def _issue(code: str) -> str:
    if code in _ISSUES:
        return _ISSUES[code]
    for prefix, text in _ISSUE_PREFIXES.items():
        if code.startswith(prefix):
            return text + code[len(prefix):]
    return code


def _card_order(card: Mapping[str, Any]) -> tuple[Any, ...]:
    span = card.get("span") or {}
    index = span.get("index")
    return (rt.mark_order(card.get("mark")), str((card.get("source") or {}).get("mark_handle") or ""),
            -1 if index is None else index)


def _level_block(views: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    for row in views:
        level = row.get("level") or {}
        if level:
            return rt.drop_empty({
                "written": level.get("written"),
                "value_m": level.get("value_m"),
                "status": "图名写明" if level.get("status") == "resolved" else "未解",
                "reason": _level_reason(str(level.get("reason") or "")) if level.get("status") != "resolved" else None,
            })
    return None


def make_beam_extractor_executor(
    port: Any | None, *, catalog: Callable[[], Mapping[str, Any]] | None = None,
) -> Callable[..., dict[str, Any]]:
    """``extract.beam_extractor`` on ``port`` (a sheet port; None answers ``precondition_missing``)."""

    def execute_beam_extractor(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        del context
        invalid = schema_error(CAPABILITY_ID, _VALIDATOR, parameters)
        if invalid is not None:
            return invalid
        if port is None or not port.drawing_ids():
            return wrap_error(
                CAPABILITY_ID, "precondition_missing", "没有可读的图纸编译产物：工程还没有编译图纸，或运行目录未就绪。",
            )
        try:
            scope = resolve_drawing_scope(parameters.get(DRAWING_IDS_FIELD), catalog() if catalog else None)
        except DrawingScopeError as error:
            return scope_error(CAPABILITY_ID, error)
        from cdm_ir.capabilities.skeleton_tools import project_set

        skeleton = project_set(port).skeleton
        mark = str(parameters.get("mark") or "").strip() or None
        page, limit, requested = rt.page_args(parameters)
        plans = beam_drawings(skeleton)

        def one(drawing: str) -> dict[str, Any]:
            return _drawing_page(port, skeleton, scope, drawing, plans, mark=mark, page=page, limit=limit,
                                 requested=requested, parameters=parameters)

        pages = in_parallel(one, list(scope.ids))
        envelope = pages[0] if len(pages) == 1 else shared_page(CAPABILITY_ID, scope, pages, limit=limit)
        if mark and not int((envelope.get("counts") or {}).get("total") or 0):
            found: dict[str, int] = {}
            for drawing, _number in plans:
                if drawing in scope.ids:
                    continue
                count = sum(1 for card in read_beams(port, drawing).instances if rt.same_mark(mark, card.get("mark")))
                if count:
                    found[drawing] = count
            note = elsewhere_warning(found, scope.catalog, what=f"梁 {mark} 的跨")
            if note:
                envelope["warnings"] = [*envelope.get("warnings", []), note]
                prepend_hints(envelope, elsewhere_hints(found, scope.catalog, tool=CAPABILITY_ID, args=parameters,
                                                        what=f"梁 {mark}"))
        return envelope

    execute_beam_extractor.capability_id = CAPABILITY_ID
    execute_beam_extractor.enabled = True
    execute_beam_extractor.read_only = True
    execute_beam_extractor.deterministic = True
    return execute_beam_extractor


def _drawing_page(
    port: Any, skeleton: Any, scope: DrawingScope, drawing: str, plans: Sequence[tuple[str, str]], *,
    mark: str | None, page: int, limit: int, requested: int | None, parameters: Mapping[str, Any],
) -> dict[str, Any]:
    label = scope.label(drawing)
    args = {key: value for key, value in parameters.items() if key != "page"}
    args[DRAWING_IDS_FIELD] = [drawing]
    if drawing not in {item for item, _ in plans}:
        kinds = sorted({registration.view_type or "未识别" for registration in skeleton.registrations
                        if registration.drawing_id == drawing})
        others = [item for item, _ in plans][:DRAWING_IDS_MAX]
        numbers = "、".join(number or item for item, number in plans[:8])
        hints = [{
            "tool": CAPABILITY_ID, "why": f"梁平面图在 {numbers}{'等' if len(plans) > 8 else ''}",
            "args": {DRAWING_IDS_FIELD: others, **({"mark": mark} if mark else {})},
        }] if others else []
        return wrap_empty(
            CAPABILITY_ID, f"{label} 不是梁平面图，没有可按跨读的梁。",
            {"drawing_id": drawing, "formal_number": scope.number(drawing), "view_types": kinds, "items": []},
            next_hints=hints,
            recovery_hint="梁在梁平面图（梁配筋图）上：从 ui.catalog.sheets 挑梁平面图再调；柱下基础顶面用 extract.foundation_extractor。",
        )
    built = read_beams(port, drawing)
    views = [row for row in built.views if row.get("drawing_id") == drawing]
    cards = [card for card in built.instances if rt.same_mark(mark, card.get("mark"))]
    cards.sort(key=_card_order)
    statuses = Counter(str(card.get("status")) for card in cards)
    located = sum(1 for card in cards if (card.get("plan") or {}).get("status") == "located")
    marks = len({(card.get("source") or {}).get("mark_handle") for card in cards})
    data: dict[str, Any] = {
        "drawing_id": drawing,
        "formal_number": scope.number(drawing),
        "level": _level_block(views),
        "counts": rt.drop_empty({
            "marks": marks, "spans": sum(1 for card in cards if (card.get("span") or {}).get("index") is not None),
            "located": located, "resolved": statuses.get("resolved"), "partial": statuses.get("partial"),
            "unplaced": statuses.get("unplaced"),
        }),
    }
    warnings: list[str] = []
    unread = [row for row in views if row.get("status") != "read"]
    for row in unread:
        status = str(row.get("status") or "")
        title = (row.get("level") or {}).get("written") or row.get("view_key")
        warnings.append(f"view_unread：{label} 的「{title}」{_VIEW_STATUS.get(status, status)}"
                        f"{'（' + str(row.get('reason')) + '）' if row.get('reason') else ''}。")
    if not views:
        warnings.append(f"view_unread：{label} 没有读到梁平面视图。")
    what = f"梁 {mark}" if mark else "梁"
    level = (data.get("level") or {}).get("written")
    summary = (
        f"{label}{('（' + level + '）') if level else ''} {what}：{marks} 个注写、{data['counts'].get('spans', 0)} 跨"
        f"（落位 {located}，跨数齐全 {statuses.get('resolved', 0)}、跨未读全 {statuses.get('partial', 0)}、未落位 {statuses.get('unplaced', 0)}）"
    )
    items = [span_item(card, skeleton) for card in cards]
    return rt.paged(CAPABILITY_ID, summary, data, items, page=page, limit=limit, requested=requested, args=args,
                    warnings=warnings)


def executors(*, compiler_outputs_dir: Any | None = None) -> dict[str, Callable[..., dict[str, Any]]]:
    port = CompilerSheetEntityPort(compiler_outputs_dir) if compiler_outputs_dir else None
    return {
        CAPABILITY_ID: make_beam_extractor_executor(port, catalog=lambda: drawing_catalog(compiler_outputs_dir)),
    }


__all__ = [
    "BEAM_VIEW_TYPES",
    "CAPABILITY_ID",
    "INPUT_SCHEMA",
    "beam_drawings",
    "beam_extractor_spec",
    "executors",
    "make_beam_extractor_executor",
    "read_beams",
    "span_item",
]
