"""``extract.structure_wall_band_extractor``: the shear walls of the drawings a call names
(``drawing_ids``: one to five, through ``drawing_scope.per_drawing``), read-only
(docs/llm-assisted-tools-architecture.md §2.6, §4.2).

Two readings of the same sheet data pack (``sheet_pack``):

- the rules (``wall_band.identify_wall_bands``, pure geometry): pairs of parallel wall lines
  80–600 mm apart in the sheet's plan views, with no mark;
- the model's recognition (``structure.shear_wall_members``, read in the background and
  checked by code, ``member_recognition``): 墙身 segments, 墙柱 and 墙梁 with the CAD handles
  they consist of, and the rows of the sheet's wall, wall-column and wall-beam tables.

Every model item says whether code verified it: ``verified`` (mark text, leader, outline or
wall lines and the sizes against this sheet's tables agree; drawing evidence through the
handles it cites), ``cross_checked`` (an unmarked wall a verified wall of another sheet checks
through the labelled axes both share, ``wall_cross_check``; it cites both sheets' handles) or
``unverified`` (a clue, with its reason). A wall or wall beam that a rule
band shares a wall line with is 一致, one only the model names 仅模型; a rule band no model
segment covers stays as 仅规则 (no mark). Every item gives the drawing, the CAD handles it
stands on and its provenance. A drawing not read yet is asked for in the background: the call
returns the rules' reading with ``data.model_reading.poll_after_s``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from cdm_ir.disciplines.structure.extractors.readers.sheet_members import (
    LINEAR_CATEGORIES,
    SHEAR_WALL_TASK_ID,
    UNVERIFIED,
    VERIFIED,
    line_geom,
    locate,
)
from cdm_ir.disciplines.structure.extractors.readers.entities import layer_role, layer_role_table
from cdm_ir.disciplines.structure.extractors.wall_band import MAX_THICKNESS, MIN_THICKNESS, identify_wall_bands
from cdm_ir.primitives.leaders import ViewLine

from .drawing_scope import DRAWING_IDS_FIELD, DRAWING_IDS_MAX, drawing_ids_property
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
from .member_recognition import CROSS_CHECKED, Recognition, handles_of, item_card, mark_of, read_recognition, task_rows
from .models import SCOPE_FIELDS, CapabilitySpec
from .paging import ENVELOPE_ITEM_LIMIT, INLINE_BUDGET, page_policy
from .wall_cross_check import clue_key, cross_checks

WALL_EXTRACTOR_ID = "extract.structure_wall_band_extractor"
WALL_MEMBERS_TASK = SHEAR_WALL_TASK_ID
CAPABILITY_VERSION = "1.2.0"
PAGE_LIMIT_DEFAULT = 30
PAGE_LIMIT_MAX = ENVELOPE_ITEM_LIMIT
RULE_PROVENANCE = "deterministic"
RULE_LABEL = "规则读出·无编号"
MEMBER_ORDER = {"wall": 0, "wall_column": 1, "wall_beam": 2}
VERIFICATION_ORDER = {VERIFIED: 0, CROSS_CHECKED: 1, UNVERIFIED: 2}
ROW_CLUES_LISTED = 12
RESPONSE_BUDGET = INLINE_BUDGET - 2_000  # room for the runtime's own warnings
WALL_FAILURE_MODES = ("invalid_input", "precondition_missing", "unknown_drawing")
_JSON_SCHEMA = "https://json-schema.org/draft/2020-12/schema"

WALL_EXTRACTOR_PURPOSE = (
    "read the shear walls of the drawings named: wall segments (墙身, mark, thickness, centre line and run with the "
    "nearest intersection of labelled axes and offsets), wall columns (墙柱, mark, shape, size, position) and wall beams "
    "(墙梁), each with the drawing, the CAD handles it consists of, its provenance and whether code verified it "
    "(verification verified / cross_checked / unverified); wall segments merged with the rules' unmarked parallel-line wall bands "
    "(一致 / 仅模型 / 仅规则); plus the rows of the drawing's wall, wall-column and wall-beam tables. A drawing not read "
    "yet is read in the background (data.model_reading.poll_after_s). Read-only; "
    f"page with page/limit (default {PAGE_LIMIT_DEFAULT}, at most {PAGE_LIMIT_MAX})"
)
WALL_EXTRACTOR_INPUT_SCHEMA: dict[str, Any] = {
    "$schema": _JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": [DRAWING_IDS_FIELD],
    "properties": {
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"要读的剪力墙图（如墙柱平面定位图、剪力墙平面图、画了剪力墙的基础或楼层平面），必填，1～{DRAWING_IDS_MAX} 张："
            "写 ui.catalog.sheets 的 drawing_id，标题栏图号（如 07/33）也认；每张图的墙身、墙柱、墙梁各自成组，"
            "本图墙身表、墙柱表、墙梁表的行一并给出，看更多图就分批调用"
        ),
        "mark": {"type": "string", "minLength": 1, "description": "墙身、墙柱或墙梁编号（如 Q-1、YBZ-3、LL1），按规范化编号精确匹配"},
        "page": {"type": "integer", "minimum": 1},
        "limit": {
            "type": "integer", "minimum": 1,
            "description": f"每页默认 {PAGE_LIMIT_DEFAULT} 条、最多 {PAGE_LIMIT_MAX} 条，超出按 {PAGE_LIMIT_MAX} 返回",
        },
    },
}
WALL_DATA_PROPERTIES = {
    **EXTRACT_DATA_PROPERTIES,
    "counts": {"type": "object"},
    "model_reading": {"type": "object"},
    "table_rows": {"type": "array", "items": {"type": "object"}},
    "table_row_clues": {"type": "array", "items": {"type": "object"}},
}


def wall_extractor_spec() -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=WALL_EXTRACTOR_ID,
        version=CAPABILITY_VERSION,
        category="deterministic_extract",
        discipline="structure",
        purpose=WALL_EXTRACTOR_PURPOSE,
        input_schema=WALL_EXTRACTOR_INPUT_SCHEMA,
        output_schema=envelope_output_schema(WALL_DATA_PROPERTIES),
        scopes=tuple(sorted(SCOPE_FIELDS)),
        prerequisites=(),
        consumes=("catalog_source",),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("capability", "schema"),
        failure_modes=WALL_FAILURE_MODES,
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=page_policy(PAGE_LIMIT_MAX),
    )


# --------------------------------------------------------------------------- the rules' bands


def _plan_lines(pack: Any) -> list[ViewLine]:
    """The pack's straight wall lines in its plan views: its wall lines (``W``) and the two-point
    polylines (``P``) on wall layers, one ``ViewLine`` per alias (handle = alias)."""

    plans = {view.key for view in pack.views if view.kind == "plan"}
    roles = layer_role_table()
    lines = []
    for alias in pack.aliases.values():
        if alias.kind not in ("wall_line", "polyline") or alias.kind == "polyline" and layer_role(alias.layer, roles) != "wall":
            continue
        geometry = line_geom(alias)
        if geometry is None:
            continue
        orientation, coord, low, high = geometry
        start, end = ((low, coord), (high, coord)) if orientation == "H" else ((coord, low), (coord, high))
        if plans and pack.view_of(((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)) not in plans:
            continue
        lines.append(ViewLine(alias.alias, alias.layer, start, end, alias.alias, alias.alias))
    return lines


def rule_bands(pack: Any) -> list[dict[str, Any]]:
    """``identify_wall_bands`` on the pack's plan wall lines, as segments in the pack's mm."""

    found = []
    for band in identify_wall_bands(_plan_lines(pack), min_width=MIN_THICKNESS, max_width=MAX_THICKNESS):
        run = band.run
        orientation = "H" if run.orientation == "h" else "V"
        low, high = run.extent

        def at(along: float, centre: float = run.center, horizontal: bool = orientation == "H") -> tuple[float, float]:
            return (along, centre) if horizontal else (centre, along)

        found.append({
            "orientation": orientation,
            "thickness_mm": int(round(band.thickness)),
            "centre_line_mm": int(round(run.center)),
            "run_mm": [int(round(low)), int(round(high))],
            "run_start": locate(pack, at(low)),
            "run_end": locate(pack, at(high)),
            "handles": sorted({handle for line in run.lines for handle in pack.aliases[line.handle].handles}),
        })
    return found


# --------------------------------------------------------------------------- merge


def _natural(text: str) -> tuple[tuple[int, int, str], ...]:
    return tuple((0, int(part), "") if part.isdigit() else (1, 0, part) for part in re.split(r"(\d+)", text) if part)


def _member_key(entry: tuple[Mapping[str, Any], str]) -> tuple[Any, ...]:
    row, verification = entry
    start = row.get("run_start") or row.get("grid") or {}
    return (
        VERIFICATION_ORDER.get(verification, len(VERIFICATION_ORDER)), MEMBER_ORDER.get(str(row.get("category")), len(MEMBER_ORDER)),
        not mark_of(row), _natural(mark_of(row)), str(start.get("grid") if isinstance(start, Mapping) else start),
    )


def merge_walls(
    bands: list[dict[str, Any]], recognition: Recognition, drawing_id: str, number: str | None,
    crossed: Mapping[Any, Mapping[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The model's members (verified, then the clues ``crossed`` checks against another sheet's
    verified walls — ``wall_cross_check.cross_checks`` — then the other clues), each an item
    card; a wall or wall beam is 一致 when a rule band shares one of its lines, else 仅模型;
    then the rule bands no member took (仅规则)."""

    crossed = crossed or {}
    by_handle: dict[str, list[int]] = {}
    for position, band in enumerate(bands):
        for handle in band["handles"]:
            by_handle.setdefault(str(handle).upper(), []).append(position)
    members = [(row, VERIFIED) for row in recognition.members]
    for row in recognition.clues():
        if row.get("category") in MEMBER_ORDER:
            source = crossed.get(clue_key(row))
            members.append(({**row, "mark": source["mark"]}, CROSS_CHECKED) if source else (row, UNVERIFIED))
    items: list[dict[str, Any]] = []
    taken: set[int] = set()
    counts = {f"{state}_{category}": 0 for state in (VERIFIED, UNVERIFIED) for category in MEMBER_ORDER}
    counts.update({f"{CROSS_CHECKED}_wall": 0, "agree": 0, "model_only": 0, "rule_only": 0})
    for row, verification in sorted(members, key=_member_key):
        category = str(row.get("category"))
        counts[f"{verification}_{category}"] = counts.get(f"{verification}_{category}", 0) + 1
        card = item_card(row, number=number, drawing_id=drawing_id, verification=verification)
        if verification == CROSS_CHECKED:
            source = crossed[clue_key(row)]
            if source.get("table_thickness_mm") is not None:
                card["table_thickness_mm"] = source["table_thickness_mm"]
            card["cross_check"] = {key: source[key] for key in ("drawing", "drawing_id", "mark", "assist_ref") if source.get(key)}
            card["evidence_refs"] = list(dict.fromkeys([*card["evidence_refs"], *source["evidence_refs"]]))
        if category in LINEAR_CATEGORIES:
            hits = sorted({position for handle in handles_of(row.get("evidence_refs") or (), drawing_id) for position in by_handle.get(handle, ())})
            taken.update(hits)
            card["model_check"] = "一致" if hits else "仅模型"
            counts["agree" if hits else "model_only"] += 1
        items.append(card)
    for position, band in enumerate(bands):
        if position in taken:
            continue
        counts["rule_only"] += 1
        items.append({
            "drawing": number or drawing_id, "drawing_id": drawing_id, "category": "墙厚带", "mark": None,
            **{key: band[key] for key in ("orientation", "thickness_mm", "centre_line_mm", "run_mm", "run_start", "run_end")},
            "provenance": RULE_PROVENANCE, "basis": "wall_band", "verification_label": RULE_LABEL,
            "evidence_refs": [f"cad:{drawing_id}:{handle}" for handle in band["handles"]],
            "model_check": "仅规则",
        })
    return items, counts


def table_rows(recognition: Recognition, number: str | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The verified rows of the sheet's wall tables, then the rows kept as clues, each by table and mark."""

    def key(row: Mapping[str, Any]) -> tuple[Any, ...]:
        return (int(row.get("table") or 0), _natural(mark_of(row)))

    rows = [item_card(row, number=number, drawing_id=recognition.drawing_id) for row in sorted(recognition.rows, key=key)]
    clues = [item_card(row, number=number, drawing_id=recognition.drawing_id, verification=UNVERIFIED)
             for row in recognition.clues() if row.get("category") == "table_row"]
    return rows, sorted(clues, key=key)


# --------------------------------------------------------------------------- executor


def _project_ref(context: Any) -> str | None:
    scope = getattr(context, "scope", None) or getattr(getattr(context, "action", None), "scope", None)
    value = scope.get("project_ref") if isinstance(scope, Mapping) else getattr(scope, "project_ref", None)
    return str(value or "").strip() or None


def _port_of(source: Any) -> Any | None:
    port = source() if source is not None and not hasattr(source, "drawing_ids") and callable(source) else source
    return None if port is None or getattr(port, "available", True) is False else port


def _int_arg(arguments: Mapping[str, Any], name: str, default: int) -> int:
    value = arguments.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} 必须是不小于 1 的整数")
    return value


def _budget_share(context: Any) -> int:
    """The bytes one drawing's page may take: the inline budget split over the drawings the call named."""

    arguments = getattr(getattr(context, "request", None), "arguments", None)
    named = arguments.get(DRAWING_IDS_FIELD) if isinstance(arguments, Mapping) else None
    count = len(named) if isinstance(named, (list, tuple)) else 1
    return RESPONSE_BUDGET // min(max(count, 1), DRAWING_IDS_MAX)


def _reading_summary(recognition: Recognition, counts: Mapping[str, int]) -> str:
    """The sheet's reading (whole sheet, before any ``mark`` filter)."""

    state = recognition.block()["state_text"]
    if recognition.poll_after_s is not None:
        return f"模型识图{state}（约 {recognition.poll_after_s} 秒后再查）"
    if recognition.state != "ready":
        return f"模型识图{state}"
    verified = (f"墙身 {counts[f'{VERIFIED}_wall']}、墙柱 {counts[f'{VERIFIED}_wall_column']}、"
                f"墙梁 {counts[f'{VERIFIED}_wall_beam']}、表格行 {counts[f'{VERIFIED}_table_row']}")
    crossed = f"；跨图已核对 墙身 {counts[f'{CROSS_CHECKED}_wall']}" if counts.get(f"{CROSS_CHECKED}_wall") else ""
    clues = sum(counts[f"{UNVERIFIED}_{category}"] for category in MEMBER_ORDER)
    return f"模型识图{state}：已核对 {verified}{crossed}；待核对线索 {clues} 条"


def make_wall_extractor_executor(
    entity_port: Any = None, *, assist_overlay: Any = None,
) -> Callable[[Mapping[str, Any], Any], dict[str, Any]]:
    """Executor of one drawing (``drawing_id``); ``catalog`` wraps it with ``per_drawing``.
    ``assist_overlay`` is the read-only overlay (never a model runner)."""

    def execute(arguments: Mapping[str, Any], context: Any) -> dict[str, Any]:
        arguments = dict(arguments or {})
        try:
            page = _int_arg(arguments, "page", 1)
            requested = _int_arg(arguments, "limit", PAGE_LIMIT_DEFAULT)
            mark = arguments.get("mark")
            if mark is not None and (not isinstance(mark, str) or not mark.strip()):
                raise ValueError("mark 必须是非空字符串")
            token = str(arguments.get("drawing_id") or "").strip()
            if not token:
                raise ValueError(f"{DRAWING_IDS_FIELD} 必填")
        except ValueError as error:
            return wrap_error(WALL_EXTRACTOR_ID, "invalid_args", str(error), details={"reason": "invalid_input"})
        port = _port_of(entity_port)
        if port is None:
            return wrap_error(
                WALL_EXTRACTOR_ID, "precondition_missing", "没有图纸解析数据（编译产物），读不了墙。",
                details={"reason": "precondition_missing"}, recovery_hint="先导入并编译图纸。",
            )
        resolve = getattr(port, "resolve_drawing_id", None)
        drawing = (resolve(token) if callable(resolve) else None) or (token if token in set(port.drawing_ids()) else None)
        if drawing is None:
            return wrap_error(WALL_EXTRACTOR_ID, "invalid_args", f"不认识图号「{token}」。", details={"reason": "unknown_drawing"})
        info = dict(port.drawing_info(drawing) or {}) if callable(getattr(port, "drawing_info", None)) else {}
        number = str(info.get("number") or drawing)
        warnings: list[str] = []
        hints: list[dict[str, Any]] = []
        try:
            from cdm_ir.disciplines.structure.extractors.readers.sheet_pack import build_sheet_pack

            bands = rule_bands(build_sheet_pack(port, drawing))
        except Exception as error:  # noqa: BLE001 - an unreadable sheet still shows what the model read
            bands = []
            warnings.append(f"rule_unreadable：{number} 的墙线没有读成（{type(error).__name__}），本页没有规则读法的墙厚带。")
        project_ref = _project_ref(context) or ""
        recognition = read_recognition(assist_overlay, WALL_MEMBERS_TASK, project_ref, drawing)
        crossed: dict[Any, dict[str, Any]] = {}
        if recognition.state == "ready" and any(row.get("category") == "wall" for row in recognition.clues()):
            crossed = cross_checks(task_rows(assist_overlay, WALL_MEMBERS_TASK, project_ref), drawing)
            for source in crossed.values():
                source["drawing"] = str((port.drawing_info(source["drawing_id"]) or {}).get("number") or source["drawing"])
        items, counts = merge_walls(bands, recognition, drawing, number, crossed)
        rows, row_clues = table_rows(recognition, number)
        counts.update({f"{VERIFIED}_table_row": len(rows), f"{UNVERIFIED}_table_row": len(row_clues)})
        if mark is not None:
            wanted = mark_of({"mark": mark})
            items = [item for item in items if item.get("mark") and mark_of(item) == wanted]
            rows = [row for row in rows if mark_of(row) == wanted]
            row_clues = [row for row in row_clues if mark_of(row) == wanted]
        limit = min(requested, PAGE_LIMIT_MAX)
        if requested > PAGE_LIMIT_MAX:
            warnings.append(f"limit 最多 {PAGE_LIMIT_MAX}，按 {PAGE_LIMIT_MAX} 返回。")
        total = len(items)
        if recognition.poll_after_s is not None:
            doing = "已请求后台读" if recognition.state == "requested" else "后台正在读"
            hints.append({
                "tool": WALL_EXTRACTOR_ID,
                "why": f"{doing} {number}（模型识图：墙身、墙柱、墙梁和墙表），约 {recognition.poll_after_s} 秒后再查同一张图",
                "args": {DRAWING_IDS_FIELD: [number]},
            })
            warnings.append(
                f"model_reading_pending：{number} 的模型识图{recognition.block()['state_text']}，本页只有规则读出的无编号墙厚带；"
                "不要据此说图上没有墙、墙柱或墙梁。"
            )
        elif recognition.state == "not_applicable":
            warnings.append(f"not_a_wall_plan：按任务的选图规则，{number} 不是剪力墙图（没有画墙的平面或墙表），模型不读这张图。")
        elif recognition.state in ("cooling", "budget_exhausted", "disabled", "not_run"):
            warnings.append(f"model_reading_unavailable：{number} 的模型识图{recognition.block()['state_text']}，本页只有规则读出的无编号墙厚带。")
        summary_tail = (
            f"{_reading_summary(recognition, counts)}；"
            f"墙段与规则墙厚带一致 {counts['agree']}、仅模型 {counts['model_only']}、仅规则（无编号）{counts['rule_only']}。"
        )

        def render(size: int, at_page: int, *, with_rows: bool, notes: tuple[str, ...] = ()) -> dict[str, Any]:
            start = (at_page - 1) * size
            chunk = items[start:start + size]
            more = start + size < total
            data: dict[str, Any] = {
                "drawing_id": number,
                "counts": {**counts, "matched": total},
                "model_reading": recognition.block(),
            }
            if with_rows and rows:
                data["table_rows"] = rows
            if with_rows and row_clues:
                data["table_row_clues"] = row_clues[:ROW_CLUES_LISTED]
            page_warnings = [*warnings, *notes]
            unverified = sum(1 for item in chunk if item.get("verification") == UNVERIFIED)
            if unverified:
                page_warnings.append(
                    f"contains_unverified_model_items：本页有 {unverified} 条“模型识别·待核对”（verification=unverified，见 reason），"
                    "只是线索，不能当图纸证据；“模型识别·已核对”的条目可凭所引 CAD 句柄当图纸证据。"
                )
            sources = sorted({item["cross_check"]["drawing"] for item in chunk if item.get("verification") == CROSS_CHECKED})
            if sources:
                page_warnings.append(
                    f"cross_checked_walls：本页有 {sum(1 for item in chunk if item.get('verification') == CROSS_CHECKED)} 条"
                    f"“模型识别·跨图已核对”：本图墙线按两图共有的带号轴线与 {'、'.join(sources)} 已核对的墙对上"
                    "（中线、走向、墙厚一致，起止在其范围内），编号取自该图（cross_check）；可凭所引两张图的句柄当图纸证据。"
                )
            page_hints = list(hints)
            if more:
                page_hints.insert(0, {
                    "tool": WALL_EXTRACTOR_ID, "why": f"还有 {total - start - len(chunk)} 条",
                    "args": {DRAWING_IDS_FIELD: [number], "page": at_page + 1, "limit": size, **({"mark": mark} if mark else {})},
                })
            summary = clip_summary(
                f"{number} 剪力墙 {total} 条（{'编号 ' + mark + '，' if mark else ''}本页 {len(chunk)} 条）；{summary_tail}"
            )
            page_block = {"page": at_page, "limit": size, "next": at_page + 1 if more else None}
            data["items"] = chunk
            if not chunk:
                return wrap_empty(
                    WALL_EXTRACTOR_ID, summary, data, total=total, page=page_block, warnings=page_warnings, next_hints=page_hints[:3],
                    recovery_hint="模型识图完成后再查；或换剪力墙图。" if recognition.state != "ready" else None,
                )
            wrap = wrap_truncated if more else wrap_ok
            return wrap(
                WALL_EXTRACTOR_ID, summary, data, counts={"total": total, "returned": len(chunk), "truncated": more},
                page=page_block, warnings=page_warnings, next_hints=page_hints[:3],
            )

        budget = _budget_share(context)
        with_rows = page == 1 or mark is not None
        envelope = render(limit, page, with_rows=with_rows)
        if host_rendered_bytes(envelope) <= budget:
            return envelope
        first = (page - 1) * limit
        for rows_kept in ((True, False) if with_rows and (rows or row_clues) else (with_rows,)):
            notes: tuple[str, ...] = () if rows_kept == with_rows else (
                f"table_rows_omitted：{number} 的墙表行（已核对 {len(rows)} 行）这一页放不下，只传这一张图、page = 1 再查可看到。",
            )
            for size in (size for size in range(limit - 1, 0, -1) if first % size == 0):
                at_page = first // size + 1
                envelope = render(size, at_page, with_rows=rows_kept, notes=(*notes, (
                    f"result_size_fit：limit {limit} 的这一页超过 {budget} 字节的返回上限，已改为 limit {size} 的第 {at_page} 页"
                    f"（内容与原页开头相同）；继续翻页请用 limit = {size}、page = {at_page + 1}。"
                )))
                if host_rendered_bytes(envelope) <= budget:
                    return envelope
        return envelope

    execute.__name__ = execute.__qualname__ = "execute_wall_extractor"
    execute.capability_id = WALL_EXTRACTOR_ID  # type: ignore[attr-defined]
    execute.enabled = True  # type: ignore[attr-defined]
    execute.read_only = True  # type: ignore[attr-defined]
    execute.deterministic = True  # type: ignore[attr-defined]
    return execute


__all__ = [
    "WALL_EXTRACTOR_ID",
    "WALL_EXTRACTOR_INPUT_SCHEMA",
    "WALL_MEMBERS_TASK",
    "make_wall_extractor_executor",
    "merge_walls",
    "rule_bands",
    "table_rows",
    "wall_extractor_spec",
]
