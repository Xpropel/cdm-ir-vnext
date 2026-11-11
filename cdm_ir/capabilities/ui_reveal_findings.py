"""ui.reveal_findings: enqueue a ``reveal_findings`` DisplayCommand for recorded findings.

Boxes come from the review store (resolved server-side at record time); the
model only names finding ids and/or a drawing. The UI changes, data does not.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from jsonschema import Draft202012Validator

from cdm_ir.capabilities.envelope import empty_counts, wrap_empty, wrap_error, wrap_ok
from cdm_ir.capabilities.review_findings_tools import schema_error
from cdm_ir.capabilities.ui_plan_check import _project_id_of
from cdm_ir.capabilities.ui_tools import _request_ids, _session_ref
from cdm_ir.review.evidence_boxes import (
    drawing_catalog,
    focus_bbox,
    resolve_drawing_id,
    sheet_frame,
)
from cdm_ir.review.findings_store import (
    finding_display_item,
    finding_drawing_ids,
)


CAPABILITY_ID = "ui.reveal_findings"
ACTION = "reveal_findings"
JSON_SCHEMA = "https://json-schema.org/draft/2020-12/schema"
MAX_REVEAL_IDS = 20
MAX_DRAWING_ITEMS = 50
OVERLAY_MODES = ("replace", "append")
DISPLAY_STATES = ("accepted", "blocked")
SUMMARY_NAMES_MAX = 6
OTHER_SHEETS_MAX = 6
SEVERITY_WORDS = {"critical": "严重", "high": "高", "medium": "中", "low": "低"}

REVEAL_FINDINGS_INPUT_SCHEMA = {
    "$schema": JSON_SCHEMA,
    "type": "object",
    "additionalProperties": False,
    "required": [],
    "properties": {
        "finding_ids": {
            "type": "array",
            "maxItems": MAX_REVEAL_IDS,
            "uniqueItems": True,
            "items": {"type": "string", "minLength": 1, "maxLength": 80},
            "description": f"review.findings.record / list 返回的 finding_id，≤{MAX_REVEAL_IDS} 条",
        },
        "drawing_id": {
            "type": "string", "minLength": 1, "maxLength": 40,
            "description": "目标图纸 drawing_id 或正式图号（如 03/12）；只给它时显示该图全部 open 问题",
        },
        "focus_finding_id": {
            "type": "string", "minLength": 1, "maxLength": 80,
            "description": "缩放聚焦的问题；缺省聚焦全部框",
        },
        "overlay_mode": {
            "type": "string",
            "enum": list(OVERLAY_MODES),
            "description": "replace（默认）替换已显示标注；append 追加",
        },
    },
}
REVEAL_DATA_PROPERTIES = {
    "display_state": {"type": "string", "enum": list(DISPLAY_STATES)},
    "reason_code": {"type": "string"},
    "drawing_id": {"type": "string"},
    "drawing_title": {"type": "string"},
    "drawing_number": {"type": "string"},
    "revealed": {"type": "array", "items": {"type": "object"}},
    "skipped": {"type": "array", "items": {"type": "object"}},
    "other_sheets": {"type": "array", "items": {"type": "object"}},
}

_VALIDATOR = Draft202012Validator(REVEAL_FINDINGS_INPUT_SCHEMA)


def make_reveal_findings_executor(
    display_port: Any,
    *,
    findings_store: Any | None = None,
    compiler_outputs_dir: Any | None = None,
):
    def execute_reveal_findings(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        invalid = schema_error(CAPABILITY_ID, _VALIDATOR, parameters)
        if invalid is not None:
            return invalid
        finding_ids = list(dict.fromkeys(
            str(item).strip() for item in parameters.get("finding_ids") or () if str(item).strip()
        ))
        drawing_token = str(parameters.get("drawing_id") or "").strip()
        if not finding_ids and not drawing_token:
            return wrap_error(
                CAPABILITY_ID, "invalid_args", "finding_ids 与 drawing_id 至少给一个。",
            )
        if findings_store is None:
            return wrap_error(
                CAPABILITY_ID, "precondition_missing", "审查问题库不可用：工程运行目录未就绪。",
            )
        project_id = _project_id_of(context)
        if not project_id:
            return wrap_error(
                CAPABILITY_ID, "invalid_args", "缺少 project_id。", details={"field": "project_id"},
            )
        catalog = drawing_catalog(compiler_outputs_dir)
        drawing_id: str | None = None
        if drawing_token:
            drawing_id = resolve_drawing_id(catalog, drawing_token)
            if drawing_id is None and catalog:
                return wrap_error(
                    CAPABILITY_ID, "not_found", f"未知图纸：{drawing_token}。",
                    recovery_hint="用 ui.catalog.sheets 取得 drawing_id，或传正式图号如 03/12。",
                )
            drawing_id = drawing_id or drawing_token
        skipped: list[dict[str, str]] = []
        if finding_ids:
            latest = findings_store.latest()
            records = []
            for finding_id in finding_ids:
                record = latest.get(finding_id)
                if record is None:
                    skipped.append({"finding_id": finding_id, "reason": "not_found"})
                elif record.get("status") != "open":
                    skipped.append(_skipped_row(finding_id, "withdrawn", record))
                else:
                    records.append(record)
            if drawing_id is None:
                drawing_id = next(
                    (drawings[0] for drawings in map(finding_drawing_ids, records) if drawings),
                    None,
                )
        else:
            records = findings_store.query(drawing_id=drawing_id, status="open")[:MAX_DRAWING_ITEMS]
        if drawing_id is None:
            return wrap_error(
                CAPABILITY_ID, "not_found",
                "所选问题都没有可定位的图纸证据，无法在图纸上标出。",
                details={"skipped": skipped},
            )
        items: list[dict[str, Any]] = []
        for record in records:
            item = finding_display_item(record, drawing_id=drawing_id)
            if not item["boxes"]:
                skipped.append(_skipped_row(str(record.get("finding_id")), "no_evidence_on_drawing", record))
                continue
            items.append(item)
        info = catalog.get(drawing_id)
        title = (info.title if info else "") or next(
            (
                str(evidence.get("drawing_title") or "")
                for record in records
                for evidence in record.get("evidence") or ()
                if isinstance(evidence, Mapping) and evidence.get("drawing_id") == drawing_id
                and evidence.get("drawing_title")
            ),
            "",
        )
        data: dict[str, Any] = {
            "drawing_id": drawing_id,
            "drawing_title": title or None,
            "drawing_number": (info.number if info else "") or None,
            "revealed": [],
            "skipped": skipped,
        }
        if not items:
            return wrap_empty(
                CAPABILITY_ID,
                f"图纸 {drawing_id} 上没有可标出的 open 问题。",
                data,
                next_hints=[{"tool": "review.findings.list", "why": "查看问题及其证据所在图纸"}],
            )
        focus_id = str(parameters.get("focus_finding_id") or "").strip()
        focus_item = next((item for item in items if item["finding_id"] == focus_id), None)
        warnings: list[str] = []
        if focus_id and focus_item is None:
            warnings.append(f"focus_finding_id 不在本次标注中，改为聚焦全部框：{focus_id}")
        if not focus_id and len(items) == 1:
            focus_item = items[0]
        focus_boxes = (
            focus_item["boxes"] if focus_item is not None
            else [box for item in items for box in item["boxes"]]
        )
        session_ref = _session_ref(context)
        request_id, turn_id, call_id = _request_ids(context, session_ref)
        command = {
            "action": ACTION,
            "request_id": request_id,
            "session_ref": session_ref,
            "turn_id": turn_id,
            "call_id": call_id,
            "project_id": project_id,
            "drawing_id": drawing_id,
            "resolved_title": title or None,
            "region_id": None,
            "render_kind": "sheet",
            "overlay_mode": str(parameters.get("overlay_mode") or "replace"),
            "items": items,
            "focus_finding_id": focus_item["finding_id"] if focus_item is not None else None,
            "focus_bbox": focus_bbox(focus_boxes, sheet_frame(compiler_outputs_dir, drawing_id)),
        }
        result = (
            display_port.enqueue_show(command) if display_port is not None
            else {"status": "blocked", "reason_code": "frontend_not_connected"}
        )
        accepted = isinstance(result, Mapping) and result.get("status") == "accepted"
        reason_code = None if accepted else str(
            (result or {}).get("reason_code") or "frontend_not_connected"
        )
        data["display_state"] = "accepted" if accepted else "blocked"
        data["reason_code"] = reason_code
        data["revealed"] = [
            {
                "finding_id": item["finding_id"],
                "label": item["label"],
                "severity": item["severity"],
                "box_count": len(item["boxes"]),
            }
            for item in items
        ]
        other_sheets = _other_sheets(findings_store, catalog, records, items, drawing_id)
        if other_sheets:
            data["other_sheets"] = other_sheets
        label = f"{info.number}《{title}》" if info is not None and info.number and title else drawing_id
        skip_note = f"（跳过 {len(skipped)} 条）" if skipped else ""
        if accepted:
            summary = f"已在 {label} 标出 {len(items)} 条问题{skip_note}：{_finding_names(items)}"
        else:
            summary = f"界面未连接，未能标出；{len(items)} 条问题已在库中，待界面连接后再标{skip_note}"
            warnings.append(reason_code or "frontend_not_connected")
        summary += "。只改界面，不改数据。"
        if other_sheets:
            remaining = "、".join(
                f"{row['drawing_number']}（{row['open_count']} 条）" for row in other_sheets
            )
            summary += f"另有 {remaining}有问题框，本次未显示。"
        return wrap_ok(
            CAPABILITY_ID, summary, data,
            counts=empty_counts(total=len(records), returned=len(items)),
            warnings=warnings,
            next_hints=[],
        )

    execute_reveal_findings.capability_id = CAPABILITY_ID
    execute_reveal_findings.enabled = True
    return execute_reveal_findings


def _other_sheets(
    findings_store: Any,
    catalog: Mapping[str, Any],
    records: list[dict[str, Any]],
    items: list[dict[str, Any]],
    drawing_id: str,
) -> list[dict[str, Any]]:
    """Other sheets of the same plan with un-withdrawn finding boxes, most findings first."""

    shown = {str(item.get("finding_id") or "") for item in items}
    entries = list(dict.fromkeys(
        str(record.get("inbox_entry_id") or "")
        for record in records
        if str(record.get("finding_id") or "") in shown and record.get("inbox_entry_id")
    ))
    open_counts: dict[str, int] = {}
    box_counts: dict[str, int] = {}
    for entry in entries:
        for record in findings_store.query(inbox_entry_id=entry, status="open"):
            for other in finding_drawing_ids(record):
                if other == drawing_id:
                    continue
                boxes = sum(
                    len(evidence.get("boxes") or ())
                    for evidence in record.get("evidence") or ()
                    if isinstance(evidence, Mapping)
                    and str(evidence.get("drawing_id") or "") == other
                )
                if not boxes:
                    continue
                open_counts[other] = open_counts.get(other, 0) + 1
                box_counts[other] = box_counts.get(other, 0) + boxes
    rows = [
        {
            "drawing_number": (catalog[other].number if other in catalog else "") or other,
            "open_count": open_counts[other],
            "box_count": box_counts[other],
        }
        for other in open_counts
    ]
    rows.sort(key=lambda row: (-row["open_count"], -row["box_count"], row["drawing_number"]))
    return rows[:OTHER_SHEETS_MAX]


def _skipped_row(finding_id: str, reason: str, record: Mapping[str, Any]) -> dict[str, str]:
    row = {"finding_id": finding_id, "reason": reason}
    if record.get("label"):
        row["label"] = str(record["label"])
    return row


def _finding_names(items: list[dict[str, Any]]) -> str:
    """``温控测温缺失（高）、筏板浇筑缺项（中）``: label and Chinese severity, never finding_id."""

    names = []
    for item in items[:SUMMARY_NAMES_MAX]:
        severity = SEVERITY_WORDS.get(str(item.get("severity") or ""))
        names.append(f"{item['label']}（{severity}）" if severity else str(item["label"]))
    more = f"等 {len(items)} 条" if len(items) > SUMMARY_NAMES_MAX else ""
    return "、".join(names) + more


__all__ = [
    "ACTION",
    "CAPABILITY_ID",
    "REVEAL_DATA_PROPERTIES",
    "REVEAL_FINDINGS_INPUT_SCHEMA",
    "make_reveal_findings_executor",
]
