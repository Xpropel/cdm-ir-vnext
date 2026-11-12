"""``extract.foundation_extractor``: foundation members, the foundation under each column, stairs and
post-pour strips, read by rule from the drawings a call names.

What a drawing holds decides what it answers (``kind`` narrows it):

- a foundation plan: rafts (``raft``: mark, thickness, top and bottom levels, concrete, the axis range
  and size of the outline, every drawing it is drawn on), isolated footings (``footing``: mark, form,
  plan size, top size, step heights h1/h2…, bottom and top levels, how many share the mark), sumps
  (``sump``: size, depth, rim and floor levels, position, host raft) and foundation beams
  (``foundation_beam``: mark, b×h, each span with its ends and levels);
- a column plan whose level band starts at the foundation top (基础顶面): each column with the top
  of the foundation under it and which foundation that is (``column_base``), from every foundation
  plan of the set;
- a stair drawing: each flight (mark, steps × riser height, treads × going, bottom and top levels)
  and landing (top level, thickness) of each stair (``stair``);
- a slab or beam plan: post-pour strips (``post_pour_strip``: storey, axis position, width, length).

Every item carries the drawing ids and CAD handles ``review.findings.record`` boxes and, when the 3D
scene has the member, its ``component_id``; what the drawing leaves open is said with the reason.
The readers are the scene's (``cdm_ir.scene3d.sources`` and ``readers/``), used read-only. Nothing
is written to Ground, no model is called.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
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

CAPABILITY_ID = "extract.foundation_extractor"
VERSION = "1.0.0"
KINDS = ("raft", "footing", "sump", "foundation_beam", "column_base", "stair", "post_pour_strip")
FOUNDATION_KINDS = ("raft", "footing", "sump", "foundation_beam")
FOUNDATION_VIEW_TYPES = frozenset({"foundation_plan"})
COLUMN_VIEW_TYPES = frozenset({"column_plan"})
MARK_MAX = 40
EVIDENCE_DRAWINGS = 3
# A column band that starts at one of these names stands on the foundation.
FOUNDATION_TOP = re.compile(r"基础顶|基顶|承台顶|筏板顶")

INPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": [DRAWING_IDS_FIELD],
    "properties": {
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"要读的图，必填，1～{DRAWING_IDS_MAX} 张：写 ui.catalog.sheets 的 drawing_id，标题栏图号（如 03/12）也认；"
            "多张图按图分组返回"
        ),
        "kind": {
            "type": "string", "enum": list(KINDS),
            "description": "只要一类（默认这张图上有的都给）：raft 筏板 | footing 独立基础 | sump 集水坑 | "
                           "foundation_beam 基础梁 | column_base 柱下基础顶面 | stair 楼梯梯段与平台 | post_pour_strip 后浇带",
        },
        "mark": {
            "type": "string", "minLength": 1, "maxLength": MARK_MAX,
            "description": "编号筛选（如 LPB1、DJj1、JL1、KZ1、AT1、楼梯1），规范化后精确匹配；column_base 按柱号或基础编号",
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
    "kinds": {"type": "array"},
    "counts": {"type": "object"},
    "footing_types": {"type": "array"},
    "groups": {"type": "array"},
    "items": {"type": "array"},
}
PURPOSE = (
    "按规则读基础与细部构件（不调模型，只读）：基础平面图的筏板（编号、厚度、顶/底标高、轴网范围）、独立基础（尺寸、h1/h2、"
    "顶/底标高、同号数量）、集水坑（尺寸、深度、坑顶/坑底标高、位置）、基础梁（b×h、各跨）；柱底为基础顶面的柱平面图上"
    "每根柱的基础顶面标高与所落基础；楼梯详图的梯段（踏步数×高、起止标高）与平台（标高、板厚）；板/梁平面的后浇带"
    "（楼层、轴线位置、宽度）。kind 只取一类、mark 按编号筛；每条带可作审查证据的 drawing_id 与 handles、3D 构件 "
    f"component_id，读不出的写明原因。每页默认 {rt.PAGE_LIMIT_DEFAULT}、最多 {rt.PAGE_LIMIT_MAX} 条，翻页用 page。"
)

_VALIDATOR = Draft202012Validator(INPUT_SCHEMA)
_KIND_NAMES = {
    "raft": "筏板", "footing": "独立基础", "sump": "集水坑", "foundation_beam": "基础梁跨", "column_base": "柱下基础顶面",
    "stair": "楼梯梯段/平台", "post_pour_strip": "后浇带",
}
_FAMILY_NAMES = {"footing": "独立基础", "foundation_beam": "基础梁", "raft": "筏板"}
_FORMS = {"sloped": "坡形", "stepped": "阶形", "cup": "杯口"}
_POSITION = {"top_face": "柱落在基础顶面范围内", "slope": "柱落在基础坡面上", "edge_tolerance": "柱在基础边缘容差内"}
_BASIS = {
    "note_default": "说明默认值",
    "bottom_plus_written_heights_22G101-3": "底标高加注写各阶高度（22G101-3）",
    "host_raft_top": "所在筏板顶面",
    "written_depth": "坑顶减注写坑深",
    "bottom_plus_written_h": "梁底加梁高 h",
    "level_difference_not_written_flush_with_raft_bottom_22G101-3": "未注高差，梁底与筏板底平（22G101-3）",
    "written_level_difference": "筏板底加注写高差",
    "mark_text": "板号标注",
    "adjacent_text": "邻近文字",
    "derived_bottom_plus_thickness": "由板底标高加板厚推出",
    "derived_top_minus_thickness": "由板面标高减板厚推出",
    "section_level_scale": "剖面标高与比例",
    "slab_note_default_top": "板说明默认板面标高",
    "slab_note_default_thickness": "板说明默认板厚",
    "dimension": "尺寸标注",
    "annotation_stack": "编号旁注写",
    "inside_outline": "轮廓内文字",
    "elevation_mark": "标高符号",
    "table_text": "表格文字",
}
_OCCURRENCE = {"mark_leader": "编号引线", "mark_inside": "编号在轮廓内", "same_axis_relative_outline": "同轴位轮廓"}
_ISSUES = {
    "outline_outside_registered_patch": "轮廓超出已对齐的图面范围，未落位",
    "view_not_located": "视图未对齐到统一轴网，给不出位置",
    "host_raft_unresolved": "所在筏板未定",
    "host_raft_top_unresolved": "所在筏板顶标高未解",
    "host_raft_bottom_unresolved": "所在筏板底标高未解",
    "grade_not_found": "混凝土等级未找到",
    "pit_depth_not_written": "坑深未写",
    "bottom_unresolved": "底标高未解",
    "slope_lines_not_found": "坡线未找到",
    "outline_unresolved": "轮廓未解",
    "outline_holds_other_marks": "轮廓内还有别的编号",
    "beam_edges_not_found": "梁边线未找到",
    "beam_end_without_column": "梁端无柱",
    "end_outside_registered_patch": "跨端点超出已对齐的图面范围",
    "mark_detail_steps_differ": "梯段编号与详图的踏步数不一致",
    "flight_width_not_written": "梯段宽图上未写",
    "flight_side_unresolved": "梯段在楼梯间哪一侧未定",
    "landing_thickness_not_drawn": "平台板厚图上未画",
    "mark_not_written_on_flight": "梯段上没写编号，按同剖面梯段编号与详图踏步数推定",
    "first_drawn_tread_on_landing_dropped": "首级画线落在平台上，按注写踏步数不计入",
    "last_drawn_tread_on_landing_dropped": "末级画线落在平台上，按注写踏步数不计入",
    "stair_region_not_found": "平面上没找到楼梯间范围，位置不全",
    "flight_outside_stair_region": "梯段落在楼梯间范围外",
    "axes_not_in_frame": "剖面轴号不在统一轴网里",
    "strip_outside_registered_patch": "后浇带超出已对齐的图面范围",
    "host_slab_top_unresolved": "所在板顶标高未解",
    "host_slab_thickness_unresolved": "所在板厚未解",
    "view_not_registered": "视图未对齐到统一轴网",
}


@dataclass(frozen=True)
class _Ctx:
    port: Any
    skeleton: Any
    project_ref: str | None


def foundation_extractor_spec() -> CapabilitySpec:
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
        timeout_seconds=120,
        validators=("input_schema", "output_schema"),
        invalidation=("capability", "schema"),
        failure_modes=("invalid_input", "not_found", "precondition_missing"),
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=page_policy(rt.PAGE_LIMIT_MAX),
    )


# --------------------------------------------------------------------------- reads (cached)


def read_foundations(port: Any, skeleton: Any) -> Any:
    from cdm_ir.scene3d.sources import foundations

    return rt.cached(port, "foundations", lambda: foundations.read({"sheet_port": port, "skeleton": skeleton}))


def read_rafts(port: Any, skeleton: Any) -> tuple[Any, ...]:
    """The marked rafts of the foundation plans, each with every drawing it is drawn on."""

    def build() -> tuple[Any, ...]:
        from cdm_ir.disciplines.structure.extractors.readers import (
            SheetNotFound,
            load_sheet,
            project_unit_factor,
            split_sheet,
        )
        from cdm_ir.disciplines.structure.extractors.readers.marked_slab import read_marked_slabs

        sheets: dict[str, Any] = {}
        units: dict[tuple[str, str], Any] = {}
        for registration in skeleton.registrations:
            if registration.view_type not in FOUNDATION_VIEW_TYPES:
                continue
            try:
                sheet = sheets.get(registration.drawing_id) or load_sheet(port, registration.drawing_id)
            except SheetNotFound:
                continue
            view = next((item for item in split_sheet(sheet).views if item.key == registration.view_key), None)
            if view is None:
                continue
            sheets[registration.drawing_id] = sheet
            unit = registration.unit if registration.unit is not None and registration.unit.proven else project_unit_factor(port, view)
            if unit is not None:
                units[(registration.drawing_id, registration.view_key)] = unit
        found: dict[tuple[str, str], Any] = {}
        for drawing_id, sheet in sheets.items():
            related = [item for key, item in sheets.items() if key != drawing_id]
            for slab in read_marked_slabs(sheet, related=related, units=units):
                if slab.slab_kind == "raft":
                    found.setdefault((slab.drawing_id, slab.mark), slab)
        return tuple(found.values())

    return rt.cached(port, "rafts", build)


def read_stairs(port: Any, skeleton: Any) -> Any:
    from cdm_ir.scene3d.sources import stairs

    return rt.cached(port, "stairs", lambda: stairs.read({"sheet_port": port, "skeleton": skeleton}))


def read_strips(port: Any, skeleton: Any) -> Any:
    from cdm_ir.scene3d.sources import post_pour_strips

    return rt.cached(port, "post_pour_strips", lambda: post_pour_strips.read({"sheet_port": port, "skeleton": skeleton}))


def base_views(skeleton: Any) -> list[Any]:
    """The column-plan views whose level band starts at the foundation top."""

    found = []
    for registration in skeleton.registrations:
        if registration.view_type not in COLUMN_VIEW_TYPES:
            continue
        ends = getattr(registration.level, "ends", None) or ()
        if ends and FOUNDATION_TOP.search(str(ends[0].written or ends[0].name or "")):
            found.append(registration)
    return found


def read_column_bases(ctx: _Ctx, drawing: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Each column of ``drawing``'s foundation-top column plans with the foundation under it."""

    def build() -> tuple[list[dict[str, Any]], list[str]]:
        from cdm_ir.disciplines.structure.extractors.readers import SheetNotFound, load_sheet, split_sheet
        from cdm_ir.disciplines.structure.extractors.readers.column_plan import read_column_plan
        from cdm_ir.scene3d.sources.foundations import foundation_top_from

        built = read_foundations(ctx.port, ctx.skeleton)
        top = rt.cached(ctx.port, "foundation_top", lambda: foundation_top_from(built))
        owners = _support_owners(built, ctx)
        items: list[dict[str, Any]] = []
        notes: list[str] = []
        for registration in base_views(ctx.skeleton):
            if registration.drawing_id != drawing:
                continue
            title = registration.level.raw or registration.view_key
            try:
                sheet = load_sheet(ctx.port, drawing)
            except SheetNotFound as error:
                notes.append(f"view_unread：「{title}」图纸读不出（{error}）。")
                continue
            view = next((item for item in split_sheet(sheet).views if item.key == registration.view_key), None)
            if view is None:
                continue
            reading = read_column_plan(view, port=ctx.port)
            if not reading.instances:
                notes.append(f"no_columns：「{title}」没有读到柱轮廓（墙柱、异形柱不在此列）。")
            shift, unlocated = _frame_shift(ctx.skeleton, registration)
            for column in reading.instances:
                items.append(_column_base_item(ctx, registration, column, top, owners, shift, unlocated))
        return items, notes

    return rt.cached(ctx.port, f"column_bases:{drawing}", build)


def _frame_shift(skeleton: Any, registration: Any) -> tuple[tuple[float, float] | None, str | None]:
    if not registration.registered or registration.frame_id is None:
        return None, "视图未对齐到统一轴网"
    if registration.frame_id == rt.MAIN_FRAME:
        return (0.0, 0.0), None
    own = skeleton.frame(registration.frame_id)
    link = getattr(own, "located_in", None)
    if link is None or link.frame_id != rt.MAIN_FRAME:
        return None, "视图在独立坐标系（附图），与基础平面不在同一轴网"
    return (float(link.tx_mm), float(link.ty_mm)), None


def _support_owners(built: Any, ctx: _Ctx) -> dict[str, dict[str, Any]]:
    """Reader id of each foundation → its drawing, mark and 3D id."""

    owners: dict[str, dict[str, Any]] = {}
    for card in built.instances:
        if card.get("family") not in ("footing", "foundation_beam"):
            continue
        source = card.get("source") or {}
        owners[str(card["component_id"])] = {
            "drawing_id": (source.get("drawing_ids") or [None])[0],
            "component_id": rt.scene_id(card["family"], card["component_id"])
            if (card.get("plan") or {}).get("status") == "located" else None,
        }
    for raft in built.rafts:
        owners[raft.component_id] = {
            "drawing_id": raft.basis.get("top", {}).get("drawing_id") or raft.drawing_id,
            "component_id": rt.raft_scene_id(ctx.project_ref, raft.mark),
        }
    return owners


def _column_base_item(
    ctx: _Ctx, registration: Any, column: Any, top: Any, owners: Mapping[str, Mapping[str, Any]],
    shift: tuple[float, float] | None, unlocated: str | None,
) -> dict[str, Any]:
    mark = column.mark.raw if column.mark is not None and getattr(column.mark, "raw", None) else None
    item: dict[str, Any] = {"kind": "column_base", "mark": mark}
    cited = [{"drawing_id": registration.drawing_id, "handles": rt.handles(column.handles, limit=4)}]
    point = None
    if shift is not None:
        framed = ctx.skeleton.to_frame(registration.drawing_id, registration.view_key, *column.center)
        if framed is not None:
            point = (framed.x_mm + shift[0], framed.y_mm + shift[1])
        else:
            unlocated = "柱心超出已对齐的图面范围"
    if point is None:
        item.update({"status": "未解", "reason": unlocated or "柱心未落位"})
        item["evidence"] = cited
        return rt.drop_empty(item)
    item["grid"] = rt.grid_text(ctx.skeleton, rt.MAIN_FRAME, point)
    answer = top.at(*point)
    if answer.get("status") != "resolved":
        nearest = answer.get("nearest") or {}
        item.update({"status": "未解", "reason": "柱下没有读到基础"
                     + (f"（最近的基础相距 {nearest['distance_mm']:.0f} mm）" if nearest.get("distance_mm") is not None else "")})
        item["evidence"] = cited
        return rt.drop_empty(item)
    owner = owners.get(str(answer.get("component_id"))) or {}
    family = str(answer.get("family") or "")
    item.update({
        "status": "已解",
        "foundation_top_m": answer.get("value_m"),
        "on": rt.drop_empty({
            "family": _FAMILY_NAMES.get(family, family), "mark": answer.get("mark"),
            "component_id": owner.get("component_id"),
        }),
        "position": _POSITION.get(str(answer.get("position")), answer.get("position")),
        "from": _basis_text(str(answer.get("basis") or "").split(":", 1)[-1]),
    })
    candidates = list(answer.get("candidates") or ())
    chosen = next((candidate for candidate in candidates if candidate.get("component_id") == answer.get("component_id")), {})
    others = [candidate for candidate in candidates if candidate is not chosen]
    if others:
        item["also_under"] = [f"{_FAMILY_NAMES.get(str(other.get('family')), other.get('family'))} {other.get('mark') or ''}"
                              f" 顶 {rt.metres(other.get('top_m'))}".strip() for other in others[:3]]
    support = rt.evidence(owner.get("drawing_id"), chosen.get("handles"), limit=4)
    if support:
        cited.append(support)
    item["evidence"] = cited
    return rt.drop_empty(item)


# --------------------------------------------------------------------------- items


def _basis_text(code: str, raw: Any = None) -> str | None:
    if not code and not raw:
        return None
    text = _BASIS.get(code, code)
    return f"{text}：{str(raw)[:60]}" if raw else text


def _issues(codes: Sequence[Any]) -> list[str]:
    return list(dict.fromkeys(_ISSUES.get(str(code), str(code)) for code in codes or ()))


def _located(card: Mapping[str, Any]) -> bool:
    return (card.get("plan") or {}).get("status") == "located"


def _drawing_of(card: Mapping[str, Any]) -> str | None:
    return ((card.get("source") or {}).get("drawing_ids") or [None])[0]


def _grid(ctx: _Ctx, card: Mapping[str, Any], *keys: str) -> Any:
    plan = card.get("plan") or {}
    if not _located(card):
        return None
    frame = plan.get("frame_id") or rt.MAIN_FRAME
    if len(keys) == 1:
        point = plan.get(keys[0])
        return rt.grid_text(ctx.skeleton, frame, point) or (plan.get("anchor") or {}).get("grid")
    return rt.drop_empty({name: rt.grid_text(ctx.skeleton, frame, plan.get(key)) for name, key in zip(("from", "to"), keys)}) or None


def raft_items(ctx: _Ctx, drawing: str) -> list[dict[str, Any]]:
    items = []
    for slab in read_rafts(ctx.port, ctx.skeleton):
        drawn = [occurrence for occurrence in slab.occurrences]
        if drawing != slab.drawing_id and drawing not in {occurrence.drawing_id for occurrence in drawn}:
            continue
        cited: dict[str, list[Any]] = defaultdict(list)
        cited[slab.drawing_id].append(slab.mark_handle)
        for value in (slab.thickness, slab.bottom_elevation, slab.top_elevation):
            if value.drawing_id:
                cited[value.drawing_id].append(value.handles)
        for occurrence in drawn:
            cited[occurrence.drawing_id].append(occurrence.outline_handles[:4])
        evidence = [item for item in (rt.evidence(key, *groups, limit=6) for key, groups in cited.items()) if item]
        evidence.sort(key=lambda item: item["drawing_id"] != drawing)
        extent = slab.grid
        grid = None
        if extent is not None and extent.x and extent.y:
            grid = f"{extent.x[0]}~{extent.x[1]}/{extent.y[0]}~{extent.y[1]}"
        items.append(rt.drop_empty({
            "kind": "raft",
            "mark": slab.mark,
            "thickness_mm": _number(slab.thickness.value),
            "top_m": _number(slab.top_elevation.value),
            "bottom_m": _number(slab.bottom_elevation.value),
            "concrete": slab.concrete.value,
            "impermeability": slab.impermeability.value,
            "from": rt.drop_empty({
                "thickness": _value_from(slab.thickness),
                "top": _value_from(slab.top_elevation),
                "bottom": _value_from(slab.bottom_elevation),
            }),
            "extent": rt.drop_empty({
                "grid": grid,
                "size_mm": [round(slab.size_mm[0]), round(slab.size_mm[1])] if slab.size_mm else None,
            }),
            "drawn_on": [f"{occurrence.formal_number or occurrence.drawing_id} {_OCCURRENCE.get(occurrence.matched_by, occurrence.matched_by)}"
                         for occurrence in drawn],
            "issues": [_conflict_text(value) for value in (slab.thickness, slab.bottom_elevation, slab.top_elevation)
                       if value.status == "conflict"] or None,
            "evidence": evidence[:EVIDENCE_DRAWINGS],
            "component_id": rt.raft_scene_id(ctx.project_ref, slab.mark),
        }))
    items.sort(key=lambda item: rt.mark_order(item.get("mark")))
    return items


def _value_from(value: Any) -> str | None:
    if value.value is None:
        return f"未解：{value.reason or value.status}"
    text = _BASIS.get(str(value.basis), value.basis or "")
    if value.raw and str(value.basis) not in ("derived_bottom_plus_thickness", "derived_top_minus_thickness"):
        text = f"{text}「{str(value.raw)[:40]}」"
    if value.status == "corroborated" and value.corroboration:
        text += f"（另 {len(value.corroboration)} 处一致）"
    return text


def _conflict_text(value: Any) -> str:
    said = "、".join(f"{getattr(item, 'value', '?')}" for item in value.conflicts[:3])
    return f"{value.quantity} 多处写法不一：{said}"


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() and abs(number) >= 10 else number


def footing_item(ctx: _Ctx, card: Mapping[str, Any]) -> dict[str, Any]:
    plan, vertical, section = card.get("plan") or {}, card.get("vertical") or {}, card.get("section_mm") or {}
    source = card.get("source") or {}
    cited = source.get("handles") or {}
    bottom, top = vertical.get("bottom") or {}, vertical.get("top") or {}
    return rt.drop_empty({
        "kind": "footing",
        "mark": card.get("mark"),
        "form": _FORMS.get(str(section.get("form")), section.get("form")),
        "size_mm": _sizes(plan.get("size_mm")),
        "top_size_mm": _sizes(plan.get("top_size_mm")),
        "h_mm": list(section.get("h_mm") or ()) or None,
        "bottom_m": bottom.get("value_m"),
        "top_m": top.get("value_m"),
        "bottom_from": _basis_text(str(bottom.get("basis") or ""), bottom.get("raw")),
        "top_from": _basis_text(str(top.get("basis") or "")),
        "grid": _grid(ctx, card, "center_mm"),
        "annotation": source.get("annotation_text"),
        "issues": _issues(card.get("issues")) or None,
        "evidence": _merged(
            rt.evidence(_drawing_of(card), cited.get("mark"), cited.get("outline"), cited.get("top"), cited.get("stack")),
            rt.evidence(bottom.get("drawing_id") or _drawing_of(card), bottom.get("handles"), limit=2),
        ),
        "component_id": rt.scene_id("footing", card.get("component_id")) if _located(card) else None,
    })


def _merged(*cited: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Evidence entries with one entry per drawing."""

    by_drawing: dict[str, list[str]] = {}
    for entry in cited:
        if entry:
            found = by_drawing.setdefault(str(entry["drawing_id"]), [])
            found.extend(handle for handle in entry["handles"] if handle not in found)
    return [{"drawing_id": drawing, "handles": found[:rt.HANDLES_MAX]} for drawing, found in by_drawing.items()]


def _sizes(value: Any) -> list[int] | None:
    if not value:
        return None
    return [round(float(item)) for item in value]


def sump_item(ctx: _Ctx, card: Mapping[str, Any]) -> dict[str, Any]:
    plan, vertical, section = card.get("plan") or {}, card.get("vertical") or {}, card.get("section_mm") or {}
    source = card.get("source") or {}
    cited = source.get("handles") or {}
    top, bottom = vertical.get("top") or {}, vertical.get("bottom") or {}
    hosts = [str(item).rsplit(":", 1)[-1] for item in (card.get("relations") or {}).get("part_of") or () if str(item).startswith("raft:")]
    top_from = _basis_text(str(top.get("basis") or ""))
    if top_from and hosts and top.get("basis") == "host_raft_top":
        top_from = f"{top_from} {hosts[0]}"
    return rt.drop_empty({
        "kind": "sump",
        "name": card.get("name") or card.get("mark"),
        "size_mm": [section.get("a"), section.get("b")] if section.get("a") else _sizes(plan.get("size_mm")),
        "depth_mm": section.get("depth"),
        "top_m": top.get("value_m"),
        "bottom_m": bottom.get("value_m"),
        "top_from": top_from,
        "bottom_from": _basis_text(str(bottom.get("basis") or "")),
        "host": hosts[0] if hosts else None,
        "grid": _grid(ctx, card, "center_mm"),
        "annotation": source.get("annotation_text"),
        "issues": _issues(card.get("issues")) or None,
        "evidence": [item for item in (rt.evidence(_drawing_of(card), cited.get("label"), cited.get("symbol"), cited.get("leader")),) if item],
        "component_id": rt.scene_id("sump", card.get("component_id")) if _located(card) else None,
    })


def foundation_beam_item(ctx: _Ctx, card: Mapping[str, Any], spans: Mapping[str, int]) -> dict[str, Any]:
    plan, vertical = card.get("plan") or {}, card.get("vertical") or {}
    source = card.get("source") or {}
    cited = source.get("handles") or {}
    top, bottom = vertical.get("top") or {}, vertical.get("bottom") or {}
    ends = plan.get("ends") or {}
    index = card.get("span_index")
    written = spans.get(str(card.get("type_id")))
    return rt.drop_empty({
        "kind": "foundation_beam",
        "mark": card.get("mark"),
        "span": (f"{index}/{written}" if written else f"{index}") if index is not None else None,
        "section_mm": list(card.get("section_mm") or ()) or None,
        "bottom_m": bottom.get("value_m"),
        "top_m": top.get("value_m"),
        "bottom_from": _basis_text(str(bottom.get("basis") or "")),
        "top_from": _basis_text(str(top.get("basis") or "")),
        "grid": _grid(ctx, card, "start_mm", "end_mm"),
        "length_mm": round(float(plan["length_mm"])) if plan.get("length_mm") is not None else None,
        "supports": f"{_END.get(ends.get('start'), ends.get('start'))}—{_END.get(ends.get('end'), ends.get('end'))}" if ends else None,
        "annotation": source.get("annotation_text"),
        "issues": _issues(card.get("issues")) or None,
        "evidence": [item for item in (rt.evidence(_drawing_of(card), cited.get("label"), cited.get("annotation"), cited.get("edges")),) if item],
        "component_id": rt.scene_id("foundation_beam", card.get("component_id")) if _located(card) else None,
    })


_END = {"column": "柱", "wall": "墙", "beam": "梁", "free": "悬挑端"}


def stair_item(ctx: _Ctx, card: Mapping[str, Any]) -> dict[str, Any]:
    plan, vertical, section = card.get("plan") or {}, card.get("vertical") or {}, card.get("section_mm") or {}
    source = card.get("source") or {}
    cited = source.get("handles") or {}
    top, bottom = vertical.get("top") or {}, vertical.get("bottom") or {}
    part = card.get("part")
    item: dict[str, Any] = {"kind": "stair", "stair": card.get("stair"), "part": "梯段" if part == "flight" else "平台" if part == "landing" else part}
    if part == "flight":
        risers, riser, treads, tread = section.get("risers"), section.get("riser"), section.get("treads"), section.get("tread")
        item.update({
            "mark": card.get("mark"),
            "steps": f"{risers}×{_short(riser)}={_short(section.get('rise'))}" if risers and riser else None,
            "treads": f"{treads}×{_short(tread)}={_short(section.get('run'))}" if treads and tread else None,
            "bottom_m": bottom.get("value_m"),
            "top_m": top.get("value_m"),
            "width_mm": section.get("width"),
            "grid": _grid(ctx, card, "start_mm", "end_mm"),
            "annotation": source.get("annotation_text"),
        })
        detail = source.get("detail") or {}
        if detail.get("marks"):
            item["detail"] = f"{'、'.join(detail['marks'])}：{detail.get('risers')}×{_short(detail.get('riser_mm'))}"
    else:
        item.update({
            "top_m": top.get("value_m"),
            "thickness_mm": _number(vertical.get("thickness_mm") or section.get("thickness")),
            "bottom_m": bottom.get("value_m"),
            "grid": _center_grid(ctx, card),
        })
    item.update({
        "issues": _issues(card.get("issues")) or None,
        "evidence": [found for found in (rt.evidence(_drawing_of(card), cited.get("mark"), cited.get("risers_text"), cited.get("treads_text"),
                                                     cited.get("lines"), cited.get("steps"), limit=6),) if found],
        "component_id": rt.scene_id("stair", card.get("component_id")) if _located(card) else None,
    })
    return rt.drop_empty(item)


def _short(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "?"
    return str(int(number)) if number.is_integer() else f"{number:g}"


def _center_grid(ctx: _Ctx, card: Mapping[str, Any]) -> str | None:
    plan = card.get("plan") or {}
    outline = plan.get("outline_mm") or ()
    if not _located(card) or not outline:
        return None
    xs = [float(point[0]) for point in outline]
    ys = [float(point[1]) for point in outline]
    return rt.grid_text(ctx.skeleton, plan.get("frame_id") or rt.MAIN_FRAME, ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2))


def strip_item(ctx: _Ctx, card: Mapping[str, Any], storeys: Mapping[tuple[str, str], str]) -> dict[str, Any]:
    plan, vertical = card.get("plan") or {}, card.get("vertical") or {}
    source = card.get("source") or {}
    cited = source.get("handles") or {}
    top = vertical.get("top") or {}
    drawing = _drawing_of(card)
    return rt.drop_empty({
        "kind": "post_pour_strip",
        "storey": storeys.get((str(drawing), str(source.get("view_key") or ""))),
        "top_m": top.get("value_m"),
        "width_mm": _number(plan.get("width_mm")),
        "width_from": _basis_text(str(plan.get("width_basis") or "")),
        "length_mm": round(float(plan["length_mm"])) if plan.get("length_mm") is not None else None,
        "grid": rt.drop_empty({
            "at": (plan.get("anchor") or {}).get("grid"),
            **(_grid(ctx, card, "start_mm", "end_mm") or {}),
        }) or None,
        "annotation": source.get("annotation_text"),
        "issues": _issues(card.get("issues")) or None,
        "evidence": [item for item in (rt.evidence(drawing, cited.get("labels"), cited.get("width"), cited.get("edges")),) if item],
        "component_id": rt.scene_id("post_pour_strip", card.get("component_id")) if _located(card) else None,
    })


# --------------------------------------------------------------------------- per drawing


def drawing_kinds(ctx: _Ctx, drawing: str) -> list[str]:
    """What ``drawing`` can answer, in ``KINDS`` order."""

    kinds: list[str] = []
    if any(slab.drawing_id == drawing or drawing in {item.drawing_id for item in slab.occurrences}
           for slab in read_rafts(ctx.port, ctx.skeleton)):
        kinds.append("raft")
    if _foundation_views(ctx, drawing):
        families = {card.get("family") for card in read_foundations(ctx.port, ctx.skeleton).instances if _drawing_of(card) == drawing}
        kinds.extend(kind for kind in FOUNDATION_KINDS[1:] if kind in families)
    if any(registration.drawing_id == drawing for registration in base_views(ctx.skeleton)):
        kinds.append("column_base")
    if any(_drawing_of(card) == drawing for card in read_stairs(ctx.port, ctx.skeleton).instances):
        kinds.append("stair")
    if any(_drawing_of(card) == drawing for card in read_strips(ctx.port, ctx.skeleton).instances):
        kinds.append("post_pour_strip")
    return kinds


def _foundation_views(ctx: _Ctx, drawing: str) -> list[Any]:
    return [registration for registration in ctx.skeleton.registrations
            if registration.drawing_id == drawing and registration.view_type in FOUNDATION_VIEW_TYPES]


def _unread_foundation_views(ctx: _Ctx, drawing: str, label: str) -> list[str]:
    rows = [row for row in read_foundations(ctx.port, ctx.skeleton).views
            if row.get("drawing_id") == drawing and row.get("status") != "read"]
    return [f"view_unread：{label} 的基础平面「{row.get('view_key')}」没有读出基础构件（{row.get('reason') or row.get('status')}）。"
            for row in rows]


def kind_items(ctx: _Ctx, drawing: str, kind: str) -> tuple[list[dict[str, Any]], list[str]]:
    """The items of one kind on ``drawing`` and the notes of what was not read."""

    notes: list[str] = []
    if kind == "raft":
        return raft_items(ctx, drawing), notes
    if kind in ("footing", "sump", "foundation_beam"):
        built = read_foundations(ctx.port, ctx.skeleton)
        cards = [card for card in built.instances if card.get("family") == kind and _drawing_of(card) == drawing]
        if kind == "footing":
            items = [footing_item(ctx, card) for card in cards]
        elif kind == "sump":
            items = [sump_item(ctx, card) for card in cards]
            for row in built.views:
                if row.get("drawing_id") == drawing and row.get("pits_without_size"):
                    notes.append(f"pit_size_not_written：{row.get('formal_number') or drawing} 另有 {len(row['pits_without_size'])} 处坑"
                                 f"未写尺寸，未列出（handles {'、'.join(row['pits_without_size'][:4])}）。")
        else:
            spans = {str(card.get("type_id")): int((card.get("section") or {}).get("spans_written") or 0)
                     for card in built.types if card.get("family") == "foundation_beam"}
            items = [foundation_beam_item(ctx, card, spans) for card in cards]
        items.sort(key=lambda item: (rt.mark_order(item.get("mark") or item.get("name")), str(item.get("span") or ""),
                                     str(item.get("grid") or "")))
        return items, notes
    if kind == "column_base":
        items, notes = read_column_bases(ctx, drawing)
        return sorted(items, key=lambda item: rt.mark_order(item.get("mark"))), list(notes)
    if kind == "stair":
        cards = [card for card in read_stairs(ctx.port, ctx.skeleton).instances if _drawing_of(card) == drawing]
        items = [stair_item(ctx, card) for card in cards]
        items.sort(key=lambda item: (rt.mark_order(item.get("stair")), _level_key(item), item.get("part") != "梯段"))
        return items, notes
    if kind == "post_pour_strip":
        storeys = {(registration.drawing_id, registration.view_key): registration.level.raw
                   for registration in ctx.skeleton.registrations if getattr(registration.level, "raw", None)}
        cards = [card for card in read_strips(ctx.port, ctx.skeleton).instances if _drawing_of(card) == drawing]
        return [strip_item(ctx, card, storeys) for card in cards], notes
    return [], notes


def _level_key(item: Mapping[str, Any]) -> float:
    for key in ("bottom_m", "top_m"):
        if isinstance(item.get(key), (int, float)):
            return float(item[key])
    return 1e9


def _matches(item: Mapping[str, Any], mark: str | None) -> bool:
    if not mark:
        return True
    names = [item.get("mark"), item.get("name"), item.get("stair"), (item.get("on") or {}).get("mark")]
    return any(rt.same_mark(mark, name) or (name and str(name) == mark) for name in names if name)


def footing_types(ctx: _Ctx, drawing: str, mark: str | None) -> list[dict[str, Any]]:
    built = read_foundations(ctx.port, ctx.skeleton)
    rows = []
    for card in built.types:
        if card.get("family") != "footing" or ((card.get("source") or {}).get("drawing_ids") or [None])[0] != drawing:
            continue
        if mark and not rt.same_mark(mark, card.get("mark")):
            continue
        section = card.get("section") or {}
        rows.append(rt.drop_empty({
            "mark": card.get("mark"),
            "count": card.get("instances"),
            "form": _FORMS.get(str(section.get("form")), section.get("form")),
            "h_mm": section.get("h_mm"),
            "size_mm": [[round(float(value)) for value in size] for size in section.get("plan_sizes_mm") or ()],
            "top_size_mm": [[round(float(value)) for value in size] for size in section.get("top_sizes_mm") or ()],
            "concrete": ((card.get("material") or {}).get("concrete")),
            "issues": _issues(card.get("issues")) or None,
        }))
    return sorted(rows, key=lambda row: rt.mark_order(row.get("mark")))


def make_foundation_extractor_executor(
    port: Any | None, *, catalog: Callable[[], Mapping[str, Any]] | None = None,
) -> Callable[..., dict[str, Any]]:
    """``extract.foundation_extractor`` on ``port`` (a sheet port; None answers ``precondition_missing``)."""

    def execute_foundation_extractor(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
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

        ctx = _Ctx(port, project_set(port).skeleton, rt.project_ref(context))
        kind = str(parameters.get("kind") or "") or None
        mark = str(parameters.get("mark") or "").strip() or None
        page, limit, requested = rt.page_args(parameters)

        def one(drawing: str) -> dict[str, Any]:
            return _drawing_page(ctx, scope, drawing, kind=kind, mark=mark, page=page, limit=limit, requested=requested,
                                 parameters=parameters)

        pages = in_parallel(one, list(scope.ids))
        envelope = pages[0] if len(pages) == 1 else shared_page(CAPABILITY_ID, scope, pages, limit=limit)
        if (kind or mark) and not int((envelope.get("counts") or {}).get("total") or 0):
            _point_elsewhere(ctx, scope, envelope, kind=kind, mark=mark, parameters=parameters)
        return envelope

    execute_foundation_extractor.capability_id = CAPABILITY_ID
    execute_foundation_extractor.enabled = True
    execute_foundation_extractor.read_only = True
    execute_foundation_extractor.deterministic = True
    return execute_foundation_extractor


def _drawing_page(
    ctx: _Ctx, scope: DrawingScope, drawing: str, *, kind: str | None, mark: str | None, page: int, limit: int,
    requested: int | None, parameters: Mapping[str, Any],
) -> dict[str, Any]:
    label = scope.label(drawing)
    args = {key: value for key, value in parameters.items() if key != "page"}
    args[DRAWING_IDS_FIELD] = [drawing]
    available = drawing_kinds(ctx, drawing)
    asked = [kind] if kind else available
    items: list[dict[str, Any]] = []
    notes: list[str] = []
    counts: dict[str, int] = {}
    for each in asked:
        found, said = kind_items(ctx, drawing, each)
        found = [item for item in found if _matches(item, mark)]
        notes.extend(said)
        if found:
            counts[each] = len(found)
        items.extend(found)
    data: dict[str, Any] = {
        "drawing_id": drawing,
        "formal_number": scope.number(drawing),
        "kinds": [_KIND_NAMES[each] for each in available],
        "counts": {_KIND_NAMES[key]: value for key, value in counts.items()},
    }
    if "footing" in asked and counts.get("footing"):
        data["footing_types"] = footing_types(ctx, drawing, mark)
    if not available:
        unread = _unread_foundation_views(ctx, drawing, label)
        nothing = _KIND_NAMES[kind] if kind else "基础构件、柱下基础顶面、楼梯或后浇带"
        return wrap_empty(
            CAPABILITY_ID,
            f"{label} 是基础平面，但没有读出基础构件。" if unread else f"{label} 上没读出{nothing}。",
            {**data, "items": []}, warnings=unread, next_hints=None if kind or mark else _where_hints(ctx, scope, kind, mark),
            recovery_hint="基础在基础平面图，柱下基础顶面在柱底为基础顶面的柱平面图，楼梯在楼梯详图，后浇带在板/梁平面图：从 ui.catalog.sheets 挑图再调。",
        )
    what = _KIND_NAMES[kind] if kind else "、".join(_KIND_NAMES[each] for each in available)
    parts = "，".join(f"{_KIND_NAMES[key]} {value}" for key, value in counts.items()) or "没读出"
    summary = f"{label} {what}{('（' + mark + '）') if mark else ''}：{parts}"
    if kind and kind not in available:
        notes.append(f"kind_not_on_drawing：{label} 上没读出{_KIND_NAMES[kind]}（这张图能读：{'、'.join(data['kinds']) or '无'}）；详图与说明里的文字用 ground.search_text 查。")
    return rt.paged(CAPABILITY_ID, summary, data, items, page=page, limit=limit, requested=requested, args=args,
                    warnings=notes)


def _where_hints(ctx: _Ctx, scope: DrawingScope, kind: str | None, mark: str | None) -> list[dict[str, Any]]:
    """Which drawings answer which kind (or ``kind``), as the call that reads them."""

    where: dict[str, list[str]] = {}
    for drawing in dict.fromkeys(registration.drawing_id for registration in ctx.skeleton.registrations):
        if drawing in scope.ids:
            continue
        for each in drawing_kinds(ctx, drawing):
            if each == "column_base" and not read_column_bases(ctx, drawing)[0]:
                continue
            if kind is None or each == kind:
                where.setdefault(each, []).append(drawing)
    drawings = list(dict.fromkeys(drawing for found in where.values() for drawing in found))[:DRAWING_IDS_MAX]
    if not drawings:
        return []
    places = "；".join(f"{_KIND_NAMES[each]}在 {'、'.join(scope.catalog[item].number if item in scope.catalog and scope.catalog[item].number else item for item in found[:4])}"
                      for each, found in where.items() if found)
    args = {DRAWING_IDS_FIELD: drawings, **({"kind": kind} if kind else {}), **({"mark": mark} if mark else {})}
    return [{"tool": CAPABILITY_ID, "why": places[:200], "args": args}]


def _counts_elsewhere(ctx: _Ctx, scope: DrawingScope, kind: str | None, mark: str | None) -> dict[str, int]:
    drawings: dict[str, None] = {}
    for registration in ctx.skeleton.registrations:
        if registration.drawing_id not in scope.ids:
            drawings.setdefault(registration.drawing_id)
    found: dict[str, int] = {}
    for drawing in drawings:
        available = drawing_kinds(ctx, drawing)
        kinds = [kind] if kind in available else [] if kind else available
        total = sum(len([item for item in kind_items(ctx, drawing, each)[0] if _matches(item, mark)]) for each in kinds)
        if total:
            found[drawing] = total
    return found


def _point_elsewhere(
    ctx: _Ctx, scope: DrawingScope, envelope: dict[str, Any], *, kind: str | None, mark: str | None,
    parameters: Mapping[str, Any],
) -> None:
    found = _counts_elsewhere(ctx, scope, kind, mark)
    what = (_KIND_NAMES[kind] if kind else "构件") + (f" {mark}" if mark else "")
    note = elsewhere_warning(found, scope.catalog, what=what)
    if note:
        envelope["warnings"] = [*envelope.get("warnings", []), note]
        prepend_hints(envelope, elsewhere_hints(found, scope.catalog, tool=CAPABILITY_ID, args=parameters, what=what))


def executors(*, compiler_outputs_dir: Any | None = None) -> dict[str, Callable[..., dict[str, Any]]]:
    port = CompilerSheetEntityPort(compiler_outputs_dir) if compiler_outputs_dir else None
    return {
        CAPABILITY_ID: make_foundation_extractor_executor(port, catalog=lambda: drawing_catalog(compiler_outputs_dir)),
    }


__all__ = [
    "CAPABILITY_ID",
    "INPUT_SCHEMA",
    "KINDS",
    "base_views",
    "drawing_kinds",
    "executors",
    "foundation_extractor_spec",
    "kind_items",
    "make_foundation_extractor_executor",
]
