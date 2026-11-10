#!/usr/bin/env python3
"""One-shot live dialogue spot-check: pick B03 axis 3, ask for params."""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from urllib.parse import quote

ORIGIN = "http://127.0.0.1:18765"
PROJECT = "Y-7-structure"
DRAWING = "B03"
HANDLE = os.environ.get("QA_AXIS_HANDLE", "53D7F")
LABEL = os.environ.get("QA_AXIS_LABEL", "3")
# Default prompt spells out the handle. Override with QA_AXIS_PROMPT to test the
# real desktop path, where the user only picks and then asks with a demonstrative.
PROMPT = os.environ.get("QA_AXIS_PROMPT", "")
# The axis line's own extent, read back from the facts. A box that does not
# sit on the axis it names still resolves, it just answers about whichever
# neighbour it happens to cross.
BBOX = {
    "53D7F": [-132362.78, -12374.31, -132362.78, 1575.95],  # B03/3 vertical
    "53D7C": [-150062.78, 485.69, -123112.78, 485.69],  # B03/C horizontal
    "53D7A": [-150062.78, -11374.31, -123112.78, -11374.31],  # B03/A horizontal
}.get(HANDLE, [-132362.78, -12374.31, -132362.78, 1575.95])


def req(method: str, path: str, body=None, timeout: int = 30):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        ORIGIN + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if body is not None else {},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as error:
        err = error.read().decode()
        raise SystemExit(f"{error.code} {path} {err[:800]}") from error


def result(payload):
    if isinstance(payload, dict) and payload.get("ok") and "result" in payload:
        return payload["result"]
    raise SystemExit("bad envelope: " + json.dumps(payload, ensure_ascii=False)[:500])


def main() -> int:
    current = result(req("GET", f"/api/v1/ui/state?project_id={PROJECT}"))
    current["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    current["drawing_id"] = DRAWING
    current["interaction_mode"] = "shower"
    current["interaction_tool"] = "pick"
    current["active_object"] = {
        "object_id": f"cad-entity:{DRAWING}:{HANDLE}",
        "object_namespace": "cad_entity",
        "drawing_id": DRAWING,
        "handle": HANDLE,
        "kind": "stroke",
        "label": LABEL,
        "bbox": BBOX,
        "fact_ref": None,
    }
    # POST answers with {accepted, updated_at}; read the snapshot back to verify.
    result(req("POST", "/api/v1/ui/state", current))
    state = result(req("GET", f"/api/v1/ui/state?project_id={PROJECT}"))
    active = state.get("active_object") or {}
    print("state_handle", active.get("handle"), "drawing", state.get("drawing_id"), flush=True)
    if active.get("handle") != HANDLE:
        # Asking about a selection that was never stored would look like a
        # model failure, so stop here instead of producing a misleading turn.
        raise SystemExit(
            f"selection was not stored: expected handle {HANDLE}, "
            f"read back {active.get('handle')!r}"
        )

    created = result(req("POST", "/api/v1/sessions", {
        "project_id": PROJECT,
        "drawing_id": DRAWING,
        "provider": "qwen-flash",
        "timeout_seconds": 120,
    }))
    sid = created["session_id"]
    print(
        "session", sid,
        "provider", created.get("provider"),
        "kernel", created.get("kernel"),
        "preset", created.get("agent_preset"),
        flush=True,
    )
    text = PROMPT or (
        f"当前已点选一条轴线（handle {HANDLE}，图纸 {DRAWING}）。"
        "请给出轴号、方向和间距。直接根据解析结果作答。"
    )
    print("prompt", text, flush=True)
    posted = result(req("POST", f"/api/v1/sessions/{quote(sid, safe=':')}/messages", {
        "text": text,
    }))
    print("posted", posted.get("status"), "turn", posted.get("turn_id"), flush=True)

    deadline = time.monotonic() + 90
    status = ""
    events: dict = {}
    while time.monotonic() < deadline:
        events = result(req(
            "GET",
            f"/api/v1/sessions/{quote(sid, safe=':')}/events?after_sequence=0",
            timeout=20,
        ))
        status = str(events.get("status") or "")
        items = events.get("chat_items") or []
        tools = []
        for item in items:
            cap = item.get("capability_id") or ""
            if cap:
                tools.append(cap)
            call = item.get("tool_call") if isinstance(item.get("tool_call"), dict) else {}
            if call.get("tool_name"):
                tools.append(call.get("tool_name"))
        kinds = sorted({str(item.get("kind")) for item in items})
        print("poll status=", status, "items=", len(items), "kinds=", kinds, "tools=", tools, flush=True)
        if status in {"idle", "done", "error", "cancelled", "failed", "complete", "completed"}:
            break
        time.sleep(2)

    print("FINAL_STATUS", status, flush=True)
    for item in (events.get("chat_items") or [])[:40]:
        kind = item.get("kind")
        cap = item.get("capability_id")
        text = item.get("text") or item.get("content") or item.get("summary") or item.get("output") or ""
        if isinstance(text, (dict, list)):
            text = json.dumps(text, ensure_ascii=False)
        if isinstance(text, str) and len(text) > 280:
            text = text[:280] + "…"
        print("ITEM", kind, cap, json.dumps(text, ensure_ascii=False)[:320], flush=True)

    try:
        result(req("POST", f"/api/v1/sessions/{quote(sid, safe=':')}/cancel", {}))
    except Exception as error:
        print("cancel", error, flush=True)
    print("SESSION_ID", sid, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
