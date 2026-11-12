"""What the shear-wall tool shows of a sheet's model recognition
(docs/llm-assisted-tools-architecture.md §2.6, §3.8, §4.2).

``read_recognition(overlay, task_id, project_ref, drawing_id)`` reads the stored, code-verified
items of one drawing task (``structure.shear_wall_members``) through the read-only overlay and
says where the reading stands:

- ``ready``: a run of the current prompt on the current pack is stored (its ``sheet:account``
  item), with its verified members and table rows and its clues (unverified hints);
- ``running`` / ``queued``: a background job reads the sheet, ``poll_after_s`` says when the same
  call is worth making again (``assist.resolve``'s rule);
- not read yet: the overlay asks the services to read it (``AssistOverlay.demand``, the job
  starts in the background, the call waits for no model) and the state is ``queued``, or
  ``requested`` while the services have not yet said whether the task reads the sheet at all;
- ``not_applicable`` (the task's rule does not read this sheet), ``cooling`` (a run fell short
  and is not asked again yet), ``budget_exhausted``, ``disabled`` (assist or the task is off),
  ``not_run`` (no background here to ask).

Verified items are drawing evidence through the CAD handles they cite (§4.2): ``verification``
is ``verified``; clues are ``unverified`` and never instances. A wall clue a verified wall of
another sheet checks (``wall_cross_check``) is ``cross_checked``: evidence through its own wall
lines and the other sheet's mark and table row.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from cdm_ir.disciplines.structure.extractors.readers.sheet_members import (
    ACCOUNT_CATEGORY,
    UNVERIFIED,
    VERIFIED,
    norm_mark,
)

from .wall_cross_check import clue_key, cross_checks

POLL_MIN_S = 15  # assist_tools.POLL_MIN_S
POLL_MAX_S = 300  # assist_tools.POLL_MAX_S
DEMAND_WAIT_S = 0.5
CROSS_CHECKED = "cross_checked"
VERIFIED_LABEL = "模型识别·已核对"
CROSS_CHECKED_LABEL = "模型识别·跨图已核对"
UNVERIFIED_LABEL = "模型识别·待核对"
LABELS = {VERIFIED: VERIFIED_LABEL, CROSS_CHECKED: CROSS_CHECKED_LABEL, UNVERIFIED: UNVERIFIED_LABEL}
CLUES_LISTED = 12
CATEGORY_LABELS = {"column": "柱", "wall_column": "墙柱", "wall": "墙身", "wall_beam": "墙梁", "table_row": "表格行"}

STATE_TEXT = {
    "ready": "已读",
    "requested": "已请求后台读，正在确认这张图要不要读",
    "running": "后台正在读",
    "queued": "已排队，后台将读",
    "not_applicable": "按任务规则这张图不需要读",
    "cooling": "上次没有读成，暂不重读",
    "budget_exhausted": "本项目的模型请求额度已用完",
    "disabled": "本项目没有开模型辅助（或此任务已关）",
    "not_run": "还没读",
}


def poll_after(eta_s: Any) -> int:
    eta = float(eta_s) if isinstance(eta_s, (int, float)) and not isinstance(eta_s, bool) else 60.0
    return min(POLL_MAX_S, max(POLL_MIN_S, math.ceil(eta)))


def handle_of(ref: str, drawing_id: str | None = None) -> str | None:
    """The handle of ``cad:<drawing>:<handle>`` (of ``drawing_id`` when given)."""

    parts = str(ref).split(":", 2)
    if len(parts) != 3 or parts[0] != "cad":
        return None
    if drawing_id is not None and parts[1].upper() != str(drawing_id).upper():
        return None
    return parts[2]


def handles_of(refs: Iterable[str], drawing_id: str | None = None) -> set[str]:
    return {handle.upper() for handle in (handle_of(ref, drawing_id) for ref in refs) if handle}


@dataclass
class Recognition:
    task_id: str
    drawing_id: str
    state: str
    members: list[dict[str, Any]] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)
    account: dict[str, Any] | None = None
    job: dict[str, Any] | None = None
    reason: str | None = None

    @property
    def poll_after_s(self) -> int | None:
        if self.state == "requested":
            return POLL_MIN_S
        if self.state not in ("running", "queued"):
            return None
        return poll_after((self.job or {}).get("eta_s"))

    def clues(self) -> list[dict[str, Any]]:
        return [{**item, "drawing_id": item.get("drawing_id") or self.drawing_id} for item in (self.account or {}).get("hints") or ()]

    def block(self, **extra: Any) -> dict[str, Any]:
        account = self.account or {}
        block: dict[str, Any] = {"task": self.task_id, "state": self.state, "state_text": STATE_TEXT.get(self.state, self.state)}
        if self.state == "ready":
            counts = dict(account.get("counts") or {})
            block.update({
                "verified_members": len(self.members),
                "verified_rows": len(self.rows),
                "clues": int(counts.get("hints") or 0),
                "rejected": int(counts.get("rejected") or 0),
                "pack_hash": account.get("pack_hash"),
            })
        if self.job:
            block["job"] = dict(self.job)
        if self.poll_after_s is not None:
            block["poll_after_s"] = self.poll_after_s
        if self.reason:
            block["reason"] = self.reason
        block.update({key: value for key, value in extra.items() if value is not None})
        return block


def read_recognition(overlay: Any, task_id: str, project_ref: str, drawing_id: str) -> Recognition:
    """See the module docstring; an overlay failure reads as ``not_run``, never fails the tool."""

    if overlay is None or getattr(overlay, "enabled", True) is False:
        return Recognition(task_id, drawing_id, "disabled")
    enabled = getattr(overlay, "task_enabled", None)
    try:
        if callable(enabled) and enabled(task_id) is False:
            return Recognition(task_id, drawing_id, "disabled")
        scope = {"project_ref": project_ref, "drawing_id": drawing_id}
        rows = [dict(row) for row in overlay.read(task_id, scope) or () if isinstance(row, Mapping)]
        job = overlay.job(task_id, scope) if callable(getattr(overlay, "job", None)) else None
    except Exception:  # noqa: BLE001 - the deterministic result stands without the overlay
        return Recognition(task_id, drawing_id, "not_run", reason="overlay_unavailable")
    found = Recognition(task_id, drawing_id, "not_run")
    for row in rows:
        if row.get("drawing_id") and str(row["drawing_id"]).upper() != drawing_id.upper():
            continue
        category = row.get("category")
        if category == ACCOUNT_CATEGORY:
            found.account = row
        elif category == "table_row":
            found.rows.append(row)
        elif category:
            found.members.append(row)
    if job:
        found.state = "queued" if job.get("state") == "queued" else "running"
        found.job = dict(job)
        return found
    if found.account is not None:
        found.state = "ready"
        return found
    found.members, found.rows = [], []
    demand = getattr(overlay, "demand", None)
    if not callable(demand):
        return found
    try:
        answer = demand(task_id, scope, wait_s=DEMAND_WAIT_S)
    except Exception:  # noqa: BLE001 - the deterministic result stands without the overlay
        return found
    state = str((answer or {}).get("state") or "queued")
    if state in ("submitted", "running", "queued", "answered"):
        found.job = dict((answer or {}).get("job") or {}) or None
        found.state = "running" if state == "running" else "requested" if found.job is None and state != "answered" else "queued"
    elif state in STATE_TEXT:
        found.state = state
        found.reason = (answer or {}).get("reason")
    return found


def task_rows(overlay: Any, task_id: str, project_ref: str) -> list[dict[str, Any]]:
    """The stored rows of every drawing of ``task_id`` (stored proposals only); [] on any failure."""

    if overlay is None or getattr(overlay, "enabled", True) is False:
        return []
    try:
        return [dict(row) for row in overlay.read(task_id, {"project_ref": project_ref}) or () if isinstance(row, Mapping)]
    except Exception:  # noqa: BLE001 - the caller goes on without the other drawings
        return []


def recognised_handles(overlay: Any, task_id: str, project_ref: str, drawing_id: str) -> dict[str, list[dict[str, Any]]]:
    """Handle → the stored recognition items of ``drawing_id`` that cite it, verified items and
    the clues of the run's account alike, each ``{"status", "assist_ref", "category", "mark",
    "handles"}``; a clue another drawing's verified wall checks (``cross_checks``) counts as
    verified, with that wall's mark and a ``cross_check`` naming it. Reads stored proposals
    only, never asks for a reading; {} on any failure."""

    rows = task_rows(overlay, task_id, project_ref)
    crossed = cross_checks(rows, drawing_id)
    found: dict[str, list[dict[str, Any]]] = {}

    def add(row: Mapping[str, Any], status: str, assist_ref: Any, **extra: Any) -> None:
        handles = sorted(handles_of(row.get("evidence_refs") or (), drawing_id))
        entry = {"status": status, "assist_ref": assist_ref, "category": row.get("category"), "mark": row.get("mark"), "handles": handles, **extra}
        for handle in handles:
            found.setdefault(handle, []).append(entry)

    for row in rows:
        if row.get("drawing_id") and str(row["drawing_id"]).upper() != drawing_id.upper():
            continue
        if row.get("category") == ACCOUNT_CATEGORY:
            for hint in row.get("hints") or ():
                if not isinstance(hint, Mapping):
                    continue
                source = crossed.get(clue_key(hint))
                if source is None:
                    add(hint, UNVERIFIED, row.get("assist_ref"))
                else:
                    add({**hint, "mark": source["mark"]}, VERIFIED, row.get("assist_ref"),
                        cross_check={key: source[key] for key in ("drawing_id", "mark", "assist_ref")})
        elif row.get("category"):
            add(row, VERIFIED, row.get("assist_ref"))
    return found


def item_card(
    row: Mapping[str, Any], *, number: str | None, drawing_id: str | None = None, verification: str = VERIFIED,
) -> dict[str, Any]:
    """A model-recognised member or table row of ``drawing_id`` as a tool card (no Ground fact behind it)."""

    keep = (
        "category", "mark", "shape", "size_x_mm", "size_y_mm", "table_size", "centre_mm", "view", "grid", "offset_x_mm", "offset_y_mm",
        "orientation", "thickness_mm", "table_thickness_mm", "centre_line_mm", "run_mm", "run_start", "run_end",
        "table", "values", "mark_cell_text", "checks", "hint_reason", "reason",
    )
    drawing_id = row.get("drawing_id") or drawing_id
    card: dict[str, Any] = {"drawing": number or drawing_id, "drawing_id": drawing_id}
    for key in keep:
        value = row.get(key)
        if value not in (None, "", [], {}):
            card[key] = value
    if "mark_cell_text" in card and card["mark_cell_text"] == card.get("mark"):
        del card["mark_cell_text"]
    if card.get("category") in CATEGORY_LABELS:
        card["category"] = CATEGORY_LABELS[card["category"]]
    card.update({
        "provenance": "llm_assisted",
        "verification": verification,
        "verification_label": LABELS.get(verification, UNVERIFIED_LABEL),
        "evidence_refs": list(row.get("evidence_refs") or ()),
    })
    if row.get("assist_ref"):
        card["assist_ref"] = row["assist_ref"]
    return card


def clue_cards(recognition: Recognition, number: str | None, *, limit: int = CLUES_LISTED) -> list[dict[str, Any]]:
    return [item_card(row, number=number, drawing_id=recognition.drawing_id, verification=UNVERIFIED) for row in recognition.clues()[:limit]]


def mark_of(row: Mapping[str, Any]) -> str:
    return norm_mark(str(row.get("mark") or ""))


__all__ = [
    "CATEGORY_LABELS",
    "CROSS_CHECKED",
    "CROSS_CHECKED_LABEL",
    "DEMAND_WAIT_S",
    "LABELS",
    "Recognition",
    "STATE_TEXT",
    "UNVERIFIED_LABEL",
    "VERIFIED_LABEL",
    "clue_cards",
    "handle_of",
    "handles_of",
    "item_card",
    "mark_of",
    "poll_after",
    "read_recognition",
    "recognised_handles",
    "task_rows",
]
