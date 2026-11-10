#!/usr/bin/env python3
"""Backend smoke suite for a RUNNING Cadh stack (bridge + dsh sidecar).

Read-only against Ground/Ledger/Commit. Talks HTTP to the bridge only:

    .venv/bin/python desktop/scripts/backend-smoke.py            # auto origin
    .venv/bin/python desktop/scripts/backend-smoke.py --origin http://127.0.0.1:18765

Scenarios: bridge health, providers catalog, drawing catalog, hit-index,
selection-resolve three states (ledger hit / ground hit / miss), the
regression library (axis ground fallback, four ground fact-kind fallbacks,
grid-intersection adoption via snapshot inheritance, and the single-object
3D chain: view.3d.readiness → view.render.request(3d, html) with cold/repeat
timing → ui.show_scene object scope), warmup + session inspection endpoints,
scripted session lifecycle (create → message → poll events → cancel).

Resolve scenarios prefer the dev test API (/api/v1/dev/*, CADH_DEV_API=1).
When the target bridge predates the dev API (404), they fall back to the
public surface: /api/v1/tools/invoke ui.selection.resolve with the loopback
tool-invoke token plus one shared scripted session. Regression-library and
warmup/sessions scenarios require the dev API and report skip without it.

Output: human summary on stderr, JSON report on stdout (and --json FILE).
Unless --no-log-sink: full report to <log-dir>/backend-smoke-latest.json
(overwrite) and one JSONL row per scenario appended to
<log-dir>/backend-smoke.jsonl (consumed by the /dev/logs metrics side).
Exit code 0 iff no scenario failed (skips do not fail the run).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parents[2]
REPORT_SCHEMA_VERSION = "1.3.0"
# One shared server-side /dev/smoke pass drives the regression-library rows.
# Order is informational only: the bridge runs its own plan order, with the
# 3D chain after grid adoption so the adopted column (KZ1 on real data)
# anchors readiness -> render -> show_scene.
REGRESSION_SCENARIOS = (
    "projects_catalog",
    "sheets_catalog",
    "resolve_ledger_hit",
    "resolve_ground_axis",
    "resolve_ground_fact_kinds",
    "grid_adoption_snapshot",
    "render_3d_readiness",
    "render_3d_request",
    "ui_show_scene_object",
)
MISS_PROBE_HANDLE = "FFFFFFFFFFFF"
HUGE_BBOX = [-1.0e12, -1.0e12, 1.0e12, 1.0e12]
SMOKE_PROMPT_TEXT = "后台冒烟测试：本消息用于验证会话链路，随后立即取消，请忽略。"
TERMINAL_SESSION_STATUSES = frozenset({"idle", "completed", "failed"})
GROUND_SAMPLE_TRIES = 30
PASS, FAIL, SKIP = "pass", "fail", "skip"


class SmokeSkip(Exception):
    """Scenario not runnable against this target/data; reported as skip."""


class HttpStatusError(Exception):
    def __init__(self, status: int, body: Any) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


class BridgeClient:
    def __init__(self, origin: str, *, timeout: float, request_id: str = "") -> None:
        self.origin = origin.rstrip("/")
        self.timeout = timeout
        # Run-level id; run_suite narrows it per scenario so bridge access
        # logs (/dev/logs?component=bridge-access&request_id=…) chain to the
        # exact scenario row in the report.
        self.run_request_id = request_id or f"backend-smoke-{uuid.uuid4().hex[:12]}"
        self.request_id = self.run_request_id

    def request(self, method: str, path: str, body: Mapping[str, Any] | None = None,
                headers: Mapping[str, str] | None = None) -> Any:
        url = self.origin + path
        data = None
        merged = {"X-Request-Id": self.request_id}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            merged["Content-Type"] = "application/json"
        merged.update(headers or {})
        request = Request(url, data=data, method=method, headers=merged)
        try:
            with urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
        except HTTPError as error:
            raw = error.read()
            parsed = _parse_json(raw)
            raise HttpStatusError(error.code, parsed) from error
        except URLError as error:
            raise ConnectionError(f"{method} {url} failed: {error.reason}") from error
        return _parse_json(raw)

    def get(self, path: str) -> Any:
        return self.request("GET", path)

    def post(self, path: str, body: Mapping[str, Any] | None = None,
             headers: Mapping[str, str] | None = None) -> Any:
        return self.request("POST", path, body=body or {}, headers=headers)


def _parse_json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"_raw": raw[:500].decode("utf-8", "replace")}


def default_origin(runtime_dir: Path) -> str:
    record = runtime_dir / "desktop-bridge.json"
    if record.is_file():
        try:
            payload = json.loads(record.read_text(encoding="utf-8"))
            origin = str(payload.get("origin") or "").strip().rstrip("/")
            if origin:
                return origin
        except (OSError, json.JSONDecodeError):
            pass
    return "http://127.0.0.1:18765"


def load_invoke_token(runtime_dir: Path) -> str:
    token_file = runtime_dir / "tool-invoke-token"
    if token_file.is_file():
        try:
            token = token_file.read_text(encoding="utf-8").strip()
            if token:
                return token
        except OSError:
            pass
    record = runtime_dir / "desktop-bridge.json"
    if record.is_file():
        try:
            payload = json.loads(record.read_text(encoding="utf-8"))
            return str(payload.get("tool_invoke_token") or "").strip()
        except (OSError, json.JSONDecodeError):
            return ""
    return ""


class SmokeRun:
    def __init__(self, client: BridgeClient, *, runtime_dir: Path,
                 project_id: str, drawing_id: str, skip_prompt: bool,
                 anchor: Mapping[str, Any] | None = None) -> None:
        self.client = client
        self.runtime_dir = runtime_dir
        self.project_id = project_id
        self.drawing_id = drawing_id
        self.skip_prompt = skip_prompt
        # Optional pick anchor {"handle", "point", "drawing_id"} pinning the
        # server-side 3D chain to one real pick (KZ1 on the real data set).
        self.anchor = dict(anchor) if anchor else None
        self.default_kind: str | None = None
        self.default_region_id: str | None = None
        self.dev_api_available: bool | None = None
        self.hit_index_handles: list[str] = []
        self.ledger_handles: list[str] = []
        self.session_id = ""
        self.invoke_token = ""
        self._regression_report: Mapping[str, Any] | None = None

    # ---------- shared helpers ----------

    def result_of(self, payload: Any) -> Any:
        if isinstance(payload, Mapping) and payload.get("ok") and "result" in payload:
            return payload["result"]
        raise AssertionError(f"bridge envelope not ok: {json.dumps(payload, ensure_ascii=False)[:300]}")

    def ensure_session(self) -> str:
        if self.session_id:
            return self.session_id
        created = self.result_of(self.client.post("/api/v1/sessions", {
            "project_id": self.project_id,
            "drawing_id": self.drawing_id,
            "provider": "scripted",
        }))
        self.session_id = str(created.get("session_id") or "")
        if not self.session_id:
            raise AssertionError("session create returned no session_id")
        return self.session_id

    def dev_resolve(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        payload = dict(body)
        payload.setdefault("project_id", self.project_id)
        return self.result_of(self.client.post("/api/v1/dev/resolve", payload))

    def invoke_resolve(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """Public-surface resolve via tools/invoke; normalizes to dev shape."""

        if not self.invoke_token:
            self.invoke_token = load_invoke_token(self.runtime_dir)
        if not self.invoke_token:
            raise SmokeSkip("tool-invoke token not found under runtime dir")
        session_id = self.ensure_session()
        response = self.client.post("/api/v1/tools/invoke", {
            "capability_id": "ui.selection.resolve",
            "session_id": session_id,
            "arguments": dict(arguments),
        }, headers={"Authorization": f"Bearer {self.invoke_token}"})
        if not isinstance(response, Mapping) or not response.get("ok"):
            raise AssertionError(f"tools/invoke transport error: {str(response)[:300]}")
        if response.get("is_error"):
            raise AssertionError(f"tools/invoke returned error: {str(response.get('error'))[:300]}")
        value = response.get("value")
        envelope = value if isinstance(value, Mapping) else {}
        data = envelope.get("data") if isinstance(envelope.get("data"), Mapping) else envelope
        hits = data.get("hits") if isinstance(data.get("hits"), list) else []
        status = "ok" if hits else "empty"
        return {
            "status": str(data.get("status") or envelope.get("status") or status),
            "hits": hits,
            "miss_reason": data.get("miss_reason"),
            "warning": (data.get("warnings") or [None])[0]
            if isinstance(data.get("warnings"), list) else data.get("warning"),
        }

    def resolve(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """Prefer /dev/resolve, fall back to tools/invoke on 404.

        The first resolve on a cold bridge builds the source cache, which on a
        large project can exceed any per-request timeout (read TimeoutError) or
        the 30s capability window (an "error" envelope via tools/invoke). The
        server keeps building the cache after the client gives up, so retry
        after a pause: later attempts hit the warm cache and return fast.
        """

        result: Mapping[str, Any] = {}
        base_limit = int(body.get("limit") or 20)
        last_error: Exception | None = None
        for attempt in range(3):
            if attempt:
                time.sleep(10.0)
            payload = dict(body)
            # Vary limit across retries so the invoke repeat-guard (identical
            # capability+arguments) never rejects the retry itself.
            payload["limit"] = min(50, max(1, base_limit - attempt))
            try:
                result = self._resolve_once(payload)
            except (TimeoutError, ConnectionError) as error:
                last_error = error
                continue
            if result.get("status") != "error":
                return result
        if not result and last_error is not None:
            raise last_error
        return result

    def _resolve_once(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        if self.dev_api_available:
            return self.dev_resolve(body)
        arguments: dict[str, Any] = {}
        for key in ("handle", "object_id", "bbox", "point", "limit",
                    "building_object_id", "building_object_ids"):
            if body.get(key) is not None:
                arguments[key] = body[key]
        drawing = str(body.get("drawing_id") or "").strip()
        if drawing and isinstance(arguments.get("bbox"), list):
            box = arguments["bbox"]
            arguments["bbox"] = {
                "xmin": box[0], "ymin": box[1], "xmax": box[2], "ymax": box[3],
                "drawing_id": drawing,
            }
        elif drawing and arguments.get("handle") and not arguments.get("object_id"):
            arguments["object_id"] = f"cad-entity:{drawing}:{arguments['handle']}"
        return self.invoke_resolve(arguments)

    # ---------- scenarios ----------

    def scenario_bridge_health(self) -> dict[str, Any]:
        health = self.result_of(self.client.get("/health"))
        if str(health.get("service")) != "cdm-ir-desktop-bridge":
            raise AssertionError(f"unexpected service: {health.get('service')!r}")
        return {
            "version": health.get("version"),
            "python": health.get("python"),
            "agent_kernel": health.get("agent_kernel"),
            "kernel_fallback_reason": health.get("agent_kernel_fallback_reason"),
        }

    def scenario_providers(self) -> dict[str, Any]:
        catalog = self.result_of(self.client.get("/api/v1/providers"))
        providers = list(catalog.get("providers") or [])
        if not providers:
            raise AssertionError("provider catalog is empty")
        return {
            "count": len(providers),
            "source": catalog.get("source"),
            "health_status": catalog.get("health_status"),
        }

    def scenario_projects(self) -> dict[str, Any]:
        catalog = self.result_of(self.client.get("/api/v1/projects"))
        projects = list(catalog.get("projects") or [])
        if not projects:
            raise AssertionError("no projects in catalog")
        known = {str(item.get("project_id")) for item in projects}
        if not self.project_id:
            self.project_id = str(projects[0]["project_id"])
        elif self.project_id not in known:
            raise AssertionError(f"project {self.project_id!r} not in catalog {sorted(known)}")
        return {"count": len(projects), "picked_project_id": self.project_id}

    def scenario_sheets(self) -> dict[str, Any]:
        if not self.project_id:
            raise SmokeSkip("no project available")
        catalog = self.result_of(
            self.client.get(f"/api/v1/projects/{quote(self.project_id)}/sheets"))
        sheets = list(catalog.get("sheets") or [])
        if not sheets:
            raise AssertionError(f"project {self.project_id} has no sheets")
        if not self.drawing_id:
            self.drawing_id = str(sheets[0]["drawing_id"])
        picked = next(
            (item for item in sheets if str(item.get("drawing_id")) == self.drawing_id),
            sheets[0],
        )
        self.default_kind = picked.get("default_kind")
        self.default_region_id = picked.get("default_region_id")
        return {
            "count": len(sheets),
            "picked_drawing_id": self.drawing_id,
            "default_kind": self.default_kind,
            "default_region_id": self.default_region_id,
        }

    def scenario_hit_index(self) -> dict[str, Any]:
        if not self.project_id or not self.drawing_id:
            raise SmokeSkip("no project/drawing available")
        query = []
        if self.default_kind:
            query.append(f"kind={quote(str(self.default_kind))}")
        if self.default_region_id:
            query.append(f"region_id={quote(str(self.default_region_id))}")
        suffix = ("?" + "&".join(query)) if query else ""
        document = self.result_of(self.client.get(
            f"/api/v1/projects/{quote(self.project_id)}/sheets/"
            f"{quote(self.drawing_id)}/hit-index{suffix}"))
        entities = list(document.get("entities") or [])
        handles: list[str] = []
        seen: set[str] = set()
        for row in entities:
            handle = str(row.get("handle") or "").strip()
            if handle and handle not in seen:
                seen.add(handle)
                handles.append(handle)
        self.hit_index_handles = handles
        return {
            "alignment": document.get("alignment"),
            "source": document.get("source"),
            "entity_count": len(entities),
            "distinct_handles": len(handles),
        }

    def scenario_dev_health(self) -> dict[str, Any]:
        try:
            health = self.result_of(self.client.get("/api/v1/dev/health"))
        except HttpStatusError as error:
            if error.status == 404:
                self.dev_api_available = False
                raise SmokeSkip(
                    "dev API disabled on target bridge (404; start with CADH_DEV_API=1)"
                ) from error
            raise
        self.dev_api_available = True
        dsh = health.get("dsh_host") if isinstance(health.get("dsh_host"), Mapping) else {}
        cache = health.get("resolve_source_cache") \
            if isinstance(health.get("resolve_source_cache"), Mapping) else {}
        return {
            "version": health.get("version"),
            "dsh_connected": dsh.get("connected"),
            "loaded_projects": health.get("loaded_projects"),
            "resolve_cache_entries": cache.get("entry_count"),
        }

    def scenario_resolve_miss(self) -> dict[str, Any]:
        if not self.project_id:
            raise SmokeSkip("no project available")
        result = self.resolve({"handle": MISS_PROBE_HANDLE})
        if result.get("status") != "empty" or result.get("hits"):
            raise AssertionError(
                f"expected empty resolve, got status={result.get('status')!r} "
                f"hits={len(result.get('hits') or [])}")
        return {
            "probe_handle": MISS_PROBE_HANDLE,
            "miss_reason": result.get("miss_reason"),
            "via": "dev_api" if self.dev_api_available else "tools_invoke",
        }

    def scenario_resolve_ledger(self) -> dict[str, Any]:
        if not self.project_id or not self.drawing_id:
            raise SmokeSkip("no project/drawing available")
        region = self.resolve({
            "drawing_id": self.drawing_id,
            "bbox": list(HUGE_BBOX),
            "limit": 50,
        })
        self.ledger_handles = [
            str(hit.get("handle") or "")
            for hit in (region.get("hits") or [])
            if hit.get("source") == "ledger" and str(hit.get("handle") or "").strip()
        ]
        if not self.ledger_handles:
            raise SmokeSkip(
                f"no committed ledger object with a handle on {self.drawing_id} "
                f"(region status={region.get('status')!r})")
        handle = self.ledger_handles[0]
        verify = self.resolve({"handle": handle, "drawing_id": self.drawing_id})
        hits = list(verify.get("hits") or [])
        if verify.get("status") != "ok" or not any(
                item.get("source") == "ledger" for item in hits):
            raise AssertionError(
                f"handle {handle} did not resolve to a ledger hit "
                f"(status={verify.get('status')!r}, hits={len(hits)})")
        primary = hits[0]
        return {
            "handle": handle,
            "hit_count": len(hits),
            "mapped_type": primary.get("mapped_type"),
            "object_revision_ref": primary.get("object_revision_ref"),
            "via": "dev_api" if self.dev_api_available else "tools_invoke",
        }

    def scenario_resolve_ground(self) -> dict[str, Any]:
        if not self.project_id:
            raise SmokeSkip("no project available")
        if self.dev_api_available:
            report = self.result_of(self.client.post("/api/v1/dev/smoke", {
                "project_id": self.project_id,
                "drawing_id": self.drawing_id,
                "prompt": False,
                "scenarios": ["projects_catalog", "sheets_catalog", "resolve_ledger_hit",
                              "resolve_ground_hit"],
            }))
            row = next(
                (item for item in (report.get("scenarios") or [])
                 if item.get("id") == "resolve_ground_hit"), None)
            if row is None:
                raise AssertionError("dev smoke report missing resolve_ground_hit")
            if row.get("status") == SKIP:
                raise SmokeSkip(f"server-side skip: {row.get('reason')}")
            if row.get("status") != PASS:
                raise AssertionError(f"server-side fail: {row.get('error')}")
            detail = dict(row.get("detail") or {})
            detail["via"] = "dev_api"
            return detail
        # Fallback: sample hit-index handles across the sheet until one
        # resolves to a ground_fact-source hit (axis/annotation family).
        exclude = set(self.ledger_handles)
        pool = [item for item in self.hit_index_handles if item not in exclude]
        if not pool:
            raise SmokeSkip("no hit-index handles available to sample")
        step = max(1, len(pool) // GROUND_SAMPLE_TRIES)
        tried = 0
        for handle in pool[::step][:GROUND_SAMPLE_TRIES]:
            tried += 1
            verify = self.resolve({"handle": handle})
            hits = list(verify.get("hits") or [])
            ground_hit = next(
                (item for item in hits if item.get("source") == "ground_fact"), None)
            if verify.get("status") == "ok" and ground_hit is not None:
                preview = ground_hit.get("preview") or {}
                return {
                    "handle": handle,
                    "tried": tried,
                    "hit_count": len(hits),
                    "fact_kind": preview.get("fact_kind"),
                    "via": "tools_invoke_sampled",
                }
        raise SmokeSkip(
            f"sampled {tried} hit-index handles without a ground_fact hit "
            "(use the dev API for fact-driven candidates)")

    def server_regression_report(self) -> Mapping[str, Any]:
        """One shared server-side /dev/smoke pass for the regression library.

        The regression scenarios (axis fallback, fact-kind fallbacks, grid
        adoption) need fact/compiler internals only the bridge process can
        reach, so they run server-side; the catalog + ledger scenarios in
        REGRESSION_SCENARIOS seed the server context (project, drawing,
        ledger handles to exclude from ground sampling).
        """

        if not self.dev_api_available:
            raise SmokeSkip("regression library requires the dev API (CADH_DEV_API=1)")
        if self._regression_report is None:
            body: dict[str, Any] = {
                "project_id": self.project_id,
                "drawing_id": self.drawing_id,
                "prompt": False,
                "scenarios": list(REGRESSION_SCENARIOS),
            }
            if self.anchor:
                body["anchor"] = self.anchor
            self._regression_report = self.result_of(
                self.client.post("/api/v1/dev/smoke", body))
        return self._regression_report

    def regression_scenario(self, scenario_id: str) -> Callable[[], dict[str, Any]]:
        def runner() -> dict[str, Any]:
            report = self.server_regression_report()
            row = next(
                (item for item in (report.get("scenarios") or [])
                 if item.get("id") == scenario_id), None)
            if row is None:
                # Older bridge builds silently drop unknown scenario names.
                raise SmokeSkip(
                    f"target bridge does not know scenario {scenario_id} "
                    "(restart the stack on current code)")
            if row.get("status") == SKIP:
                raise SmokeSkip(f"server-side skip: {row.get('reason')}")
            if row.get("status") != PASS:
                raise AssertionError(f"server-side fail: {row.get('error')}")
            detail = dict(row.get("detail") or {})
            detail["via"] = "dev_api_smoke"
            detail["server_duration_ms"] = row.get("duration_ms")
            return detail
        return runner

    def scenario_dev_warmup(self) -> dict[str, Any]:
        """Read-only warmup probe (GET only; POST trigger is covered by unit
        tests and deliberately not fired against the shared dev bridge)."""

        if not self.dev_api_available:
            raise SmokeSkip("warmup probe requires the dev API (CADH_DEV_API=1)")
        if not self.project_id:
            raise SmokeSkip("no project available")
        status = self.result_of(self.client.get(
            f"/api/v1/dev/warmup?project_id={quote(self.project_id)}"))
        for key in ("runtime_loaded", "building_model_import",
                    "resolve_warmup_scheduled", "resolve_cache"):
            if key not in status:
                raise AssertionError(f"warmup status missing key {key!r}")
        cache = status.get("resolve_cache") or {}
        return {
            "runtime_loaded": status.get("runtime_loaded"),
            "building_model_import": status.get("building_model_import"),
            "resolve_warmup_scheduled": status.get("resolve_warmup_scheduled"),
            "resolve_cache_cached": cache.get("cached"),
            "import_pending": status.get("import_pending"),
        }

    def scenario_dev_sessions(self) -> dict[str, Any]:
        if not self.dev_api_available:
            raise SmokeSkip("session inspection requires the dev API (CADH_DEV_API=1)")
        listing = self.result_of(self.client.get("/api/v1/dev/sessions"))
        for key in ("active_count", "active", "session_count", "sessions"):
            if key not in listing:
                raise AssertionError(f"sessions listing missing key {key!r}")
        detail: dict[str, Any] = {
            "active_count": listing.get("active_count"),
            "session_count": listing.get("session_count"),
        }
        if self.session_id:
            tail = self.result_of(self.client.get(
                f"/api/v1/dev/sessions?session_id={quote(self.session_id, safe=':')}&tail=5"))
            session = tail.get("session") or {}
            if str(session.get("session_id")) != self.session_id:
                raise AssertionError(
                    f"session tail returned {session.get('session_id')!r}, "
                    f"expected {self.session_id!r}")
            detail["tail_session_id"] = self.session_id
            detail["tail_status"] = tail.get("status")
            detail["tail_chat_items"] = len(tail.get("chat_items") or [])
        return detail

    def scenario_session_lifecycle(self) -> dict[str, Any]:
        if not self.project_id or not self.drawing_id:
            raise SmokeSkip("no project/drawing available")
        session_id = self.ensure_session()
        detail: dict[str, Any] = {"session_id": session_id, "provider": "scripted"}
        posted = False
        if not self.skip_prompt:
            # No scripted adapter in the dsh sidecar: cancel immediately so
            # the default (real) model never completes a turn.
            post = self.result_of(self.client.post(
                f"/api/v1/sessions/{quote(session_id, safe=':')}/messages",
                {"text": SMOKE_PROMPT_TEXT}))
            posted = True
            detail["turn_id"] = post.get("turn_id")
            detail["post_status"] = post.get("status")
        cancel = self.result_of(self.client.post(
            f"/api/v1/sessions/{quote(session_id, safe=':')}/cancel", {}))
        detail["cancel_accepted"] = bool(cancel.get("accepted"))
        detail["prompted"] = posted
        deadline = time.monotonic() + 15.0
        final_status = ""
        polls = 0
        while time.monotonic() < deadline:
            polls += 1
            events = self.result_of(self.client.get(
                f"/api/v1/sessions/{quote(session_id, safe=':')}/events?after_sequence=0"))
            final_status = str(events.get("status") or "")
            if final_status in TERMINAL_SESSION_STATUSES:
                detail["chat_items"] = len(events.get("chat_items") or [])
                break
            time.sleep(0.5)
        detail["polls"] = polls
        detail["final_status"] = final_status
        if not detail["cancel_accepted"]:
            raise AssertionError("session cancel was not accepted")
        if final_status not in TERMINAL_SESSION_STATUSES:
            raise AssertionError(
                f"session did not reach a terminal state within 15s "
                f"(last status={final_status!r})")
        return detail


def run_suite(run: SmokeRun) -> dict[str, Any]:
    plan: list[tuple[str, Callable[[], dict[str, Any]]]] = [
        ("bridge_health", run.scenario_bridge_health),
        ("providers_catalog", run.scenario_providers),
        ("drawing_catalog_projects", run.scenario_projects),
        ("drawing_catalog_sheets", run.scenario_sheets),
        ("hit_index", run.scenario_hit_index),
        ("dev_api_health", run.scenario_dev_health),
        ("resolve_miss", run.scenario_resolve_miss),
        ("resolve_ledger_hit", run.scenario_resolve_ledger),
        ("resolve_ground_hit", run.scenario_resolve_ground),
        ("resolve_ground_axis", run.regression_scenario("resolve_ground_axis")),
        ("resolve_ground_fact_kinds", run.regression_scenario("resolve_ground_fact_kinds")),
        ("grid_adoption_snapshot", run.regression_scenario("grid_adoption_snapshot")),
        ("render_3d_readiness", run.regression_scenario("render_3d_readiness")),
        ("render_3d_request", run.regression_scenario("render_3d_request")),
        ("ui_show_scene_object", run.regression_scenario("ui_show_scene_object")),
        ("dev_warmup_probe", run.scenario_dev_warmup),
        ("scripted_session_lifecycle", run.scenario_session_lifecycle),
        # After the lifecycle so an active session exists to tail.
        ("dev_sessions_inspect", run.scenario_dev_sessions),
    ]
    rows: list[dict[str, Any]] = []
    totals = {PASS: 0, FAIL: 0, SKIP: 0}
    started_at = datetime.now(timezone.utc).isoformat()
    started = time.monotonic()
    for scenario_id, runner in plan:
        row: dict[str, Any] = {"id": scenario_id}
        # Scenario-scoped X-Request-Id: chains this row to the exact bridge
        # access-log lines (and [rid]-tagged app-log lines) it produced.
        run.client.request_id = f"{run.client.run_request_id}-{scenario_id}"
        row["request_id"] = run.client.request_id
        tick = time.monotonic()
        try:
            row["detail"] = runner()
            row["status"] = PASS
        except SmokeSkip as skip:
            row["status"] = SKIP
            row["reason"] = str(skip)
        except Exception as error:  # noqa: BLE001 — report, never crash the suite
            row["status"] = FAIL
            row["error"] = f"{type(error).__name__}: {error}"
            row["traceback"] = traceback.format_exc(limit=4)
        row["duration_ms"] = int((time.monotonic() - tick) * 1000)
        row["ts"] = datetime.now(timezone.utc).isoformat()
        totals[row["status"]] += 1
        rows.append(row)
    run.client.request_id = run.client.run_request_id
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "suite": "backend-smoke",
        "ts": datetime.now(timezone.utc).isoformat(),
        "request_id": run.client.run_request_id,
        "ok": totals[FAIL] == 0,
        "status": PASS if totals[FAIL] == 0 else FAIL,
        "target": run.client.origin,
        "project_id": run.project_id or None,
        "drawing_id": run.drawing_id or None,
        "dev_api_available": run.dev_api_available,
        "started_at": started_at,
        "duration_ms": int((time.monotonic() - started) * 1000),
        "totals": totals,
        "scenarios": rows,
    }


def print_summary(report: Mapping[str, Any]) -> None:
    icon = {PASS: "PASS", FAIL: "FAIL", SKIP: "SKIP"}
    lines = [
        f"backend-smoke @ {report.get('target')}  "
        f"project={report.get('project_id')} drawing={report.get('drawing_id')} "
        f"dev_api={report.get('dev_api_available')}",
    ]
    for row in report.get("scenarios") or []:
        status = str(row.get("status"))
        line = f"  [{icon.get(status, status.upper())}] {row.get('id')} ({row.get('duration_ms')}ms)"
        if status == FAIL:
            line += f"  {row.get('error')}"
        elif status == SKIP:
            line += f"  {row.get('reason')}"
        lines.append(line)
    totals = report.get("totals") or {}
    lines.append(
        f"  == pass={totals.get(PASS, 0)} fail={totals.get(FAIL, 0)} "
        f"skip={totals.get(SKIP, 0)} in {report.get('duration_ms')}ms ==")
    print("\n".join(lines), file=sys.stderr)


def write_log_sinks(report: Mapping[str, Any], log_dir: Path) -> None:
    """Dual sink agreed with the logging/metrics side (CH-4):

    - backend-smoke-latest.json: full report, overwritten each run.
    - backend-smoke.jsonl: append-only, one row per scenario plus one suite
      row; flat fields ts/suite/case/status/duration_ms/request_id/error.
    """

    log_dir.mkdir(parents=True, exist_ok=True)
    latest = log_dir / "backend-smoke-latest.json"
    latest.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    base = {
        "suite": report.get("suite") or "backend-smoke",
        "target": report.get("target"),
        "schema_version": report.get("schema_version"),
    }
    run_ts = report.get("ts") or report.get("started_at")
    rows: list[dict[str, Any]] = []
    for scenario in report.get("scenarios") or []:
        row = dict(base)
        row["ts"] = scenario.get("ts") or run_ts
        row["case"] = scenario.get("id")
        row["status"] = scenario.get("status")
        row["duration_ms"] = scenario.get("duration_ms")
        row["request_id"] = scenario.get("request_id") or report.get("request_id")
        error = scenario.get("error") or scenario.get("reason")
        if error:
            row["error"] = str(error)[:500]
        rows.append(row)
    totals = report.get("totals") or {}
    rows.append({
        **base,
        "ts": run_ts,
        "case": "_suite",
        "status": report.get("status"),
        "duration_ms": report.get("duration_ms"),
        "request_id": report.get("request_id"),
        "detail": {
            "pass": totals.get(PASS, 0),
            "fail": totals.get(FAIL, 0),
            "skip": totals.get(SKIP, 0),
            "project_id": report.get("project_id"),
            "dev_api_available": report.get("dev_api_available"),
        },
    })
    with (log_dir / "backend-smoke.jsonl").open("a", encoding="utf-8") as sink:
        for row in rows:
            sink.write(json.dumps(row, ensure_ascii=False) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--origin", default="", help="bridge origin (default: .runtime/desktop-bridge.json)")
    parser.add_argument("--runtime-dir", default=str(REPO_ROOT / ".runtime"))
    parser.add_argument("--project", default="", help="project_id (default: first in catalog)")
    parser.add_argument("--drawing", default="", help="drawing_id (default: first sheet)")
    parser.add_argument("--json", default="", help="also write the JSON report to this file")
    parser.add_argument("--timeout", type=float, default=60.0, help="per-request timeout seconds")
    parser.add_argument("--skip-prompt", action="store_true",
                        help="lifecycle without posting a message (no sidecar prompt at all)")
    parser.add_argument("--log-dir", default="",
                        help="report sink directory (default: <runtime-dir>/logs)")
    parser.add_argument("--no-log-sink", action="store_true",
                        help="do not write backend-smoke-latest.json / backend-smoke.jsonl")
    parser.add_argument("--anchor", default="",
                        help="JSON pick anchor for the 3D chain, e.g. "
                             '\'{"handle":"54F80","point":[x,y],"drawing_id":"B03"}\'')
    args = parser.parse_args(argv)
    anchor: dict[str, Any] | None = None
    if args.anchor.strip():
        try:
            parsed = json.loads(args.anchor)
        except json.JSONDecodeError as error:
            parser.error(f"--anchor must be a JSON object: {error}")
        if not isinstance(parsed, Mapping):
            parser.error("--anchor must be a JSON object")
        anchor = dict(parsed)
    runtime_dir = Path(args.runtime_dir).expanduser()
    origin = args.origin.strip() or default_origin(runtime_dir)
    client = BridgeClient(origin, timeout=args.timeout)
    run = SmokeRun(
        client,
        runtime_dir=runtime_dir,
        project_id=args.project.strip(),
        drawing_id=args.drawing.strip(),
        skip_prompt=bool(args.skip_prompt),
        anchor=anchor,
    )
    report = run_suite(run)
    print_summary(report)
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.json:
        Path(args.json).expanduser().write_text(rendered + "\n", encoding="utf-8")
    if not args.no_log_sink:
        log_dir = Path(args.log_dir).expanduser() if args.log_dir else runtime_dir / "logs"
        try:
            write_log_sinks(report, log_dir)
        except OSError as error:
            print(f"log sink write failed: {error}", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
