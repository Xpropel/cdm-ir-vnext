#!/usr/bin/env python3
"""Ask one question and print the tools plus the answer.

Used to tell a persona that never reaches the model apart from a persona the
model reads and ignores: the two look identical from the regression matrix.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

BASE = os.environ.get("CH4_BRIDGE", "http://127.0.0.1:18765")
PROJECT = os.environ.get("CH4_PROJECT", "Y-7-structure")
DRAWING = os.environ.get("CH4_DRAWING", "B03")


def http(method: str, path: str, body: Any = None, timeout: int = 60) -> Any:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        f"{BASE}{path}",
        data=data,
        method=method,
        headers={"content-type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        return json.loads(exc.read().decode())


def envelope(payload: Any) -> Any:
    if isinstance(payload, dict) and not payload.get("ok", True):
        raise SystemExit(f"bridge error: {payload.get('error')}")
    if isinstance(payload, dict):
        for key in ("result", "data"):
            if key in payload:
                return payload[key]
    return payload


def main() -> int:
    question = sys.argv[1] if len(sys.argv) > 1 else "这个对象的参数是什么？间距是多少？"
    handle = os.environ.get("CH4_HANDLE")
    if handle:
        # The endpoint takes the whole snapshot, so read-modify-write it the way
        # the matrix does rather than posting the selection fields on their own.
        state = envelope(http("GET", f"/api/v1/ui/state?project_id={PROJECT}"))
        state["updated_at"] = (
            datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        )
        state["drawing_id"] = DRAWING
        state["interaction_mode"] = "shower"
        state["interaction_tool"] = "pick"
        state["active_object"] = {
            "object_id": f"cad-entity:{DRAWING}:{handle}",
            "drawing_id": DRAWING,
            "handle": handle,
            "kind": "stroke",
            "label": os.environ.get("CH4_LABEL", "3"),
            "bbox": json.loads(os.environ["CH4_BBOX"]) if os.environ.get("CH4_BBOX") else None,
            "fact_ref": None,
        }
        http("POST", "/api/v1/ui/state", state)
        back = envelope(http("GET", f"/api/v1/ui/state?project_id={PROJECT}"))
        active = back.get("active_object") or {}
        if active.get("handle") != handle:
            raise SystemExit(f"ui/state did not keep the selection: {active.get('handle')!r}")
        print("active_object:", json.dumps(active, ensure_ascii=False))

    created = envelope(http("POST", "/api/v1/sessions", {
        "project_id": PROJECT,
        "drawing_id": DRAWING,
        "provider": os.environ.get("CH4_PROVIDER", "qwen-flash"),
        "timeout_seconds": 120,
    }))
    session_id = created["session_id"]
    path = f"/api/v1/sessions/{quote(session_id, safe=':')}"
    envelope(http("POST", f"{path}/messages", {"text": question}))

    deadline = time.monotonic() + 120
    events: dict[str, Any] = {}
    while time.monotonic() < deadline:
        events = envelope(http("GET", f"{path}/events?after_sequence=0", timeout=30))
        if str(events.get("status") or "") in {
            "idle", "done", "error", "cancelled", "failed", "complete", "completed"
        }:
            break
        time.sleep(2)

    items = events.get("chat_items") or []
    tools = [
        str(item.get("capability_id"))
        for item in items
        if item.get("capability_id")
    ]
    answer = " ".join(
        str(item.get("text") or "") for item in items if item.get("kind") == "assistant"
    ).strip()
    print("question:", question)
    print("tools   :", tools)
    print("answer  :", answer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
