"""ui.show_plan_check: enqueue a DisplayCommand; do not recompute pairing."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cdm_ir.capabilities.envelope import (
    empty_counts,
    wrap_empty,
    wrap_error,
    wrap_ok,
)
from cdm_ir.capabilities.plan_tools import (
    INCOMPLETE_INDEX_MESSAGE,
    IncompletePlanIndexError,
    _context_scope,
    _drawing_records,
    _latest_facts,
    _resolve_index,
    _value,
    match_plan_documents,
)
from cdm_ir.capabilities.ui_tools import _request_ids, _session_ref
from cdm_ir.plan.cross_check import cross_check_params, summary_counts
from cdm_ir.plan.rules import PARAM_TYPES, canonicalize_param_type


CAPABILITY_ID = "ui.show_plan_check"
CARD_LIMIT = 40
FILENAME_RECOVERY = (
    "先调用 plan.list，把返回的 stored_name 或 original_name 原样传入 "
    "plan_filename，禁止猜测或改写。"
)


def make_show_plan_check_executor(display_port: Any, bound_index: Any | None = None):
    def execute_show_plan_check(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        raw_name = parameters.get("plan_filename")
        if not isinstance(raw_name, str) or not raw_name.strip():
            return wrap_error(
                CAPABILITY_ID, "invalid_args", "缺少 plan_filename。",
                details={"field": "plan_filename"},
            )
        plan_filename = raw_name
        index = _resolve_index(context, bound_index)
        if index is None:
            return wrap_error(
                CAPABILITY_ID, "precondition_missing", "Ground 索引不存在，请先建立索引。",
            )
        scope = _context_scope(context)
        try:
            hits = match_plan_documents(index, scope, plan_filename)
        except IncompletePlanIndexError as error:
            return _incomplete_index_error(error)
        if len(hits) != 1:
            return wrap_error(
                CAPABILITY_ID,
                "not_found",
                "所选择的文档不存在",
                recovery_hint=FILENAME_RECOVERY,
                details={"plan_filename": plan_filename, "matched": len(hits)},
            )
        doc = hits[0]
        parsed_scope, scope_error = _parse_scope(parameters.get("scope"))
        if scope_error is not None:
            return scope_error
        findings_arg = parameters.get("findings")
        if findings_arg is not None and not isinstance(findings_arg, (list, tuple)):
            return wrap_error(CAPABILITY_ID, "invalid_args", "findings 必须是数组。")
        notes, wanted_ids, findings_error = _parse_findings(findings_arg)
        if findings_error is not None:
            return findings_error
        inbox_entry_id = str(doc.get("inbox_entry_id") or "")
        try:
            plan_params = _plan_params(index, scope, inbox_entry_id)
            if not plan_params:
                return _no_params(doc, plan_filename, inbox_entry_id)
            members = {str(item.get("member_id_norm") or "") for item in plan_params}
            drawing = _drawing_records(index, scope, members)
        except IncompletePlanIndexError as error:
            return _incomplete_index_error(error)
        findings = cross_check_params(plan_params, drawing)
        cards = [item.to_card() for item in findings]
        filtered, filter_error = _filter_cards(cards, parsed_scope, wanted_ids, notes)
        if filter_error is not None:
            return filter_error
        counts = _counts_from_cards(filtered if wanted_ids is not None else cards, findings)
        issue_only = parsed_scope["issue_only"]
        if wanted_ids is None and issue_only:
            shown_all = [item for item in filtered if item.get("status") != "consistent"]
        else:
            shown_all = filtered
        project_id = _project_id_of(context)
        if not project_id:
            return wrap_error(
                CAPABILITY_ID, "invalid_args", "缺少 project_id。",
                details={"field": "project_id"},
            )
        session_ref = _session_ref(context)
        request_id, turn_id, call_id = _request_ids(context, session_ref)
        command = {
            "action": "show_plan_check",
            "request_id": request_id,
            "session_ref": session_ref,
            "turn_id": turn_id,
            "call_id": call_id,
            "project_id": project_id,
            "plan_filename": plan_filename,
            "stored_name": doc.get("stored_name"),
            "original_name": doc.get("original_name"),
            "inbox_entry_id": inbox_entry_id,
            "findings": shown_all,
            "summary_counts": counts,
            "issue_only": issue_only,
        }
        warnings: list[str] = []
        enqueue_result = display_port.enqueue_show(command)
        delivered = True
        if isinstance(enqueue_result, Mapping) and enqueue_result.get("status") == "blocked":
            delivered = False
            warnings.append(str(enqueue_result.get("reason_code") or "frontend_not_connected"))
        p0 = int(counts.get("p0") or 0)
        four = {
            "consistent": int(counts.get("consistent") or 0),
            "deviation": int(counts.get("deviation") or 0),
            "missing_in_drawing": int(counts.get("missing_in_drawing") or 0),
            "missing_in_plan": int(counts.get("missing_in_plan") or 0),
        }
        display_state = {
            "queued": delivered,
            "delivered": delivered,
            "action": "show_plan_check",
            "request_id": request_id,
            "finding_count": len(shown_all),
            "p0_count": p0,
            "plan_filename": plan_filename,
            "inbox_entry_id": inbox_entry_id,
        }
        data = {
            "plan_filename": plan_filename,
            "stored_name": doc.get("stored_name"),
            "original_name": doc.get("original_name"),
            "inbox_entry_id": inbox_entry_id,
            "title": doc.get("title"),
            "summary_counts": counts,
            "display_state": display_state,
        }
        label = doc.get("original_name") or doc.get("stored_name") or plan_filename
        drawing_id = _first_drawing_id(shown_all)
        if wanted_ids is not None and wanted_ids == []:
            return wrap_ok(
                CAPABILITY_ID,
                _plan_check_summary(label, 0, p0, four, delivered=delivered, empty_list=True),
                data,
                counts=empty_counts(total=0, returned=0, truncated=False),
                warnings=warnings,
                next_hints=_ok_hints(drawing_id),
            )
        if not shown_all:
            empty_summary = "对上了文档，当前范围没有可列问题"
            if not delivered:
                empty_summary += "。已生成核对结果，待界面连接后显示"
            return wrap_empty(
                CAPABILITY_ID,
                empty_summary,
                data,
                warnings=warnings,
                next_hints=[
                    {"tool": "plan.cross_check", "why": "放宽 scope 再对一次"},
                ],
            )
        return wrap_ok(
            CAPABILITY_ID,
            _plan_check_summary(label, len(shown_all), p0, four, delivered=delivered),
            data,
            counts=empty_counts(total=len(shown_all), returned=0, truncated=False),
            warnings=warnings,
            next_hints=_ok_hints(drawing_id),
        )

    execute_show_plan_check.capability_id = CAPABILITY_ID
    execute_show_plan_check.enabled = True
    return execute_show_plan_check


def _parse_scope(raw: Any) -> tuple[dict[str, Any], dict[str, Any] | None]:
    parsed: dict[str, Any] = {
        "storey_id": "",
        "drawing_ids": [],
        "member_ids": [],
        "param_types": set(),
        "issue_only": True,
    }
    if raw is None:
        return parsed, None
    if not isinstance(raw, Mapping):
        return parsed, wrap_error(CAPABILITY_ID, "invalid_args", "scope 必须是对象。")
    storey = raw.get("storey_id")
    if storey is not None:
        if not isinstance(storey, str):
            return parsed, wrap_error(CAPABILITY_ID, "invalid_args", "scope.storey_id 必须是字符串。")
        parsed["storey_id"] = storey.strip()
    for key in ("drawing_ids", "member_ids", "param_types"):
        value = raw.get(key)
        if value is None:
            continue
        if not isinstance(value, (list, tuple)):
            return parsed, wrap_error(CAPABILITY_ID, "invalid_args", f"scope.{key} 必须是数组。")
        parsed[key] = [str(item) for item in value if str(item).strip()]
    if parsed["param_types"]:
        wanted = {canonicalize_param_type(str(item)) for item in parsed["param_types"]}
        unknown = sorted(item for item in wanted if item not in PARAM_TYPES)
        if unknown:
            return parsed, wrap_error(
                CAPABILITY_ID,
                "invalid_args",
                "param_types 必须是闭集：" + " / ".join(PARAM_TYPES) + "。",
                details={"fields": ["param_types"], "unknown": unknown, "closed_set": list(PARAM_TYPES)},
            )
        parsed["param_types"] = wanted
    if "issue_only" in raw:
        parsed["issue_only"] = bool(raw.get("issue_only"))
    return parsed, None


def _parse_findings(
    raw: Any,
) -> tuple[dict[str, str], list[str] | None, dict[str, Any] | None]:
    if raw is None:
        return {}, None, None
    notes: dict[str, str] = {}
    ids: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping) or not str(item.get("finding_id") or "").strip():
            return {}, None, wrap_error(
                CAPABILITY_ID, "invalid_args", "findings 每项必须有 finding_id。",
            )
        finding_id = str(item["finding_id"])
        if finding_id in seen:
            continue
        seen.add(finding_id)
        ids.append(finding_id)
        note = item.get("note")
        if note is not None:
            notes[finding_id] = str(note)
    return notes, ids, None


def _plan_params(index: Any, scope: Any, inbox_entry_id: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in _latest_facts(index, "plan_param", scope):
        value = _value(item)
        if inbox_entry_id and str(value.get("inbox_entry_id") or "") != inbox_entry_id:
            continue
        row = dict(value)
        row["fact_ref"] = str(item.get("record_id") or "")
        row["unit"] = item.get("unit") or value.get("unit")
        rows.append(row)
    return rows


def _no_params(doc: Mapping[str, Any], plan_filename: str, inbox_entry_id: str) -> dict[str, Any]:
    """Nothing to reconcile: no pane is opened, and nothing may read as "all consistent"."""

    label = doc.get("original_name") or doc.get("stored_name") or plan_filename
    return wrap_empty(
        CAPABILITY_ID,
        f"未做对账：《{label}》没有抽出可核对的参数，核对区未打开；不能据此说一致或没有问题，请改用审查流程。",
        {
            "plan_filename": plan_filename,
            "stored_name": doc.get("stored_name"),
            "original_name": doc.get("original_name"),
            "inbox_entry_id": inbox_entry_id,
            "title": doc.get("title"),
            "summary_counts": summary_counts([]),
        },
        next_hints=[
            {"tool": "plan.read", "why": "逐段读方案原文，按审查流程找问题"},
            {"tool": "plan.locate", "why": "为方案段落找图纸候选证据"},
        ],
    )


def _incomplete_index_error(error: Exception) -> dict[str, Any]:
    return wrap_error(
        CAPABILITY_ID,
        "precondition_missing",
        INCOMPLETE_INDEX_MESSAGE,
        recovery_hint="使用标准 SQLite GroundIndex 或重建 Ground 索引后再查。",
        details={"reason": str(error)},
    )


def _filter_cards(
    cards: list[dict[str, Any]],
    scope: Mapping[str, Any],
    wanted_ids: list[str] | None,
    notes: Mapping[str, str],
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    by_id = {str(item.get("finding_id") or ""): item for item in cards}
    if wanted_ids is not None:
        missing = [item for item in wanted_ids if item not in by_id]
        if missing:
            return [], wrap_error(
                CAPABILITY_ID,
                "invalid_args",
                "findings 含有当次引擎结果中不存在的 finding_id。",
                details={"unknown_finding_ids": missing},
            )
        selected = []
        for finding_id in wanted_ids:
            card = dict(by_id[finding_id])
            if finding_id in notes:
                card["note"] = notes[finding_id]
            selected.append(card)
        return selected, None
    from cdm_ir.plan.normalize import normalize_member_id

    member_filters: list[str] = []
    for raw in scope.get("member_ids") or ():
        parsed = normalize_member_id(str(raw))
        member_filters.append(parsed["member_id_norm"] if parsed else str(raw).strip().upper())
    storey = str(scope.get("storey_id") or "")
    drawing_ids = set(scope.get("drawing_ids") or ())
    param_types = set(scope.get("param_types") or ())
    out: list[dict[str, Any]] = []
    for item in cards:
        if member_filters and str(item.get("member_id_norm") or "") not in member_filters:
            continue
        if param_types and str(item.get("param_type") or "") not in param_types:
            continue
        align = item.get("align") if isinstance(item.get("align"), Mapping) else {}
        if storey and str(align.get("storey_id") or "") != storey:
            continue
        if drawing_ids:
            locate = item.get("locate") if isinstance(item.get("locate"), Mapping) else {}
            ground = item.get("ground_ref") if isinstance(item.get("ground_ref"), Mapping) else {}
            drawing_id = str(locate.get("drawing_id") or ground.get("drawing_id") or "")
            if drawing_id not in drawing_ids:
                continue
        out.append(item)
    return out, None


def _counts_from_cards(
    cards: list[dict[str, Any]],
    findings: list[Any],
) -> dict[str, int]:
    if findings and len(cards) == len(findings):
        return summary_counts(findings)
    counts = {
        "consistent": 0, "deviation": 0, "missing_in_drawing": 0, "missing_in_plan": 0,
        "p0": 0, "p1": 0, "p2": 0, "insufficient": 0,
    }
    for item in cards:
        status = str(item.get("status") or "")
        if status in counts:
            counts[status] += 1
        sev = str(item.get("severity") or "")
        key = {"P0": "p0", "P1": "p1", "P2": "p2", "insufficient": "insufficient"}.get(sev)
        if key:
            counts[key] += 1
    return counts


def _first_drawing_id(cards: list[dict[str, Any]]) -> str:
    for item in cards:
        locate = item.get("locate") if isinstance(item.get("locate"), Mapping) else {}
        drawing_id = str(locate.get("drawing_id") or "").strip()
        if drawing_id:
            return drawing_id
    return ""


def _project_id_of(context: Any) -> str:
    scope = getattr(context, "scope", None)
    raw = str(getattr(scope, "project_ref", "") or "") if scope is not None else ""
    if not raw:
        action = getattr(context, "action", None)
        action_scope = getattr(action, "scope", None)
        raw = str(getattr(action_scope, "project_ref", "") or "")
    project_id = raw[8:] if raw.startswith("project:") else raw
    return project_id.strip()


def _ok_hints(drawing_id: str) -> list[dict[str, str]]:
    hints: list[dict[str, str]] = []
    if drawing_id:
        hints.append({"tool": "ui.show_sheet", "why": "打开对应页"})
    hints.append({"tool": "plan.search", "why": "看方案原文 quote"})
    return hints


def _plan_check_summary(
    label: str,
    shown_count: int,
    p0: int,
    four: Mapping[str, int],
    *,
    delivered: bool,
    empty_list: bool = False,
) -> str:
    if empty_list:
        head = f"已对照《{label}》打开核对区，列表为空。"
    else:
        head = (
            f"已对照《{label}》列出 {shown_count} 条问题（P0 {p0}；"
            f"一致 {four['consistent']}，偏差 {four['deviation']}，"
            f"图缺 {four['missing_in_drawing']}，方案缺 {four['missing_in_plan']}）。"
        )
    if not delivered:
        return head + "已生成核对结果，待界面连接后显示。以图纸为准，待人确认。"
    if empty_list:
        return head + "以图纸为准，待人确认。"
    return head + "全表已入核对区，本信封只回摘要。以图纸为准，待人确认。"


__all__ = ["CAPABILITY_ID", "CARD_LIMIT", "make_show_plan_check_executor"]
