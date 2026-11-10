#!/usr/bin/env python3
"""Concurrency budget benchmark: tool calls DURING a building-model import.

Machine verification for the cold-start P1 extended acceptance criteria
(task_mta8a12h / task_mtac1qv1): while a project's building-model import is
running (subprocess worker), concurrent read calls must stay within budget:

    view.object.browse / view.object.card / view.object.properties  < 10 s
    ui.selection.resolve (via /dev/resolve)                          < 30 s

Run against an ISOLATED bridge instance (own port + own runtime dir); never
point it at the shared development stack:

    .venv/bin/python desktop/scripts/concurrency-budget-bench.py \
        --runtime-dir .runtime-bench --origin http://127.0.0.1:18899

Prerequisite for a real import window: the target project's project.json
must have a stale/absent building_model_import_signature (wipe the stamp on
the isolated copy), otherwise the import is skipped and there is nothing to
measure; the bench then fails with "no import window".

Flow: trigger POST /dev/warmup (async), pre-create the worker sessions while
the runtime loads, wait for the import window to open (GET /dev/warmup
building_model_import.state == "running"), harvest object refs with one fast
in-window /dev/resolve, then sample the window with worker threads -- each
view worker owns one scripted session and rotates card -> properties ->
browse (rotation keeps the invoke repeat-guard quiet; the optimized import
window is short, so the cheap calls sample first); resolve workers hit the
session-free /dev/resolve. Sampling stops when the import leaves "running".

Verdict per call kind uses the STRICT reading of the budget: every single
call inside the window must finish under budget (max < budget), no errors.
The report also carries P50/P95 for context.

The default worker profile (1 view worker + 1 resolve worker) matches the
acceptance semantics: one model session issuing view calls while resolves
run in parallel. --view-workers N>1 is a STRESS profile: N sessions each
looping view calls concurrently; measured on Y-7, 3 stacked browse calls
during the import window exceed browse's own 10s capability timeout
(idle browse is already ~3.7s), so expect stress runs to fail on browse.

Measurement semantics (aligned with CH-2):
- view.* capability timeout is 10s (view_tools.py), which COINCIDES with
  the view budget: a breach surfaces as a "timeout" error envelope at
  ~10s wall time. Capability timeouts truncate but do not cancel -- the
  abandoned executor thread keeps running, so consecutive timeouts in a
  stress run can cascade; distinguish contention from cascade when
  reading stress reports. ui.selection.resolve timeout is 30s, same
  coincidence with the resolve budget.
- The "running" window reported by hub.building_model_import_status()
  includes the parent-side post-import refresh (runtime reopen plus a
  forced resolve re-warmup, ~3s) before the state flips to "ok", so the
  sampled window is slightly wider than the raw subprocess import --
  a conservative direction for budget verification.
- Worker rotation varies the invoke signature on every call, so the
  per-session InvokeRepeatGuard (repeated_identical_call) never trips;
  any guard rejection would surface as an error sample, not a fake
  millisecond-level pass.

Output mirrors backend-smoke: human summary on stderr, JSON report on
stdout (and --json FILE); unless --no-log-sink, full report to
<log-dir>/concurrency-budget-bench-latest.json and flat JSONL rows
(ts/suite/case/status/duration_ms/request_id/error) appended to
<log-dir>/concurrency-budget-bench.jsonl. Exit 0 iff every budget held.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parents[2]
REPORT_SCHEMA_VERSION = "1.2.0"
SUITE = "concurrency-budget-bench"
PASS, FAIL, SKIP = "pass", "fail", "skip"

VIEW_KINDS = ("view.object.browse", "view.object.card", "view.object.properties")
RESOLVE_KIND = "ui.selection.resolve"
MISS_PROBE_HANDLE = "FFFFFFFFFFFF"
HUGE_BBOX = [-1.0e12, -1.0e12, 1.0e12, 1.0e12]


class HttpStatusError(Exception):
    def __init__(self, status: int, body: Any) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


class BridgeClient:
    """One client per worker thread; request_id chains samples to access logs."""

    def __init__(self, origin: str, *, timeout: float, request_id: str) -> None:
        self.origin = origin.rstrip("/")
        self.timeout = timeout
        self.request_id = request_id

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
            raise HttpStatusError(error.code, _parse_json(error.read())) from error
        except URLError as error:
            reason = error.reason
            if isinstance(reason, TimeoutError):
                raise TimeoutError(f"{method} {url} timed out") from error
            raise ConnectionError(f"{method} {url} failed: {reason}") from error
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


def result_of(payload: Any) -> Any:
    if isinstance(payload, Mapping) and payload.get("ok") and "result" in payload:
        return payload["result"]
    raise AssertionError(
        f"bridge envelope not ok: {json.dumps(payload, ensure_ascii=False)[:300]}")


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
    return "http://127.0.0.1:18899"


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


class Bench:
    def __init__(self, args: argparse.Namespace) -> None:
        self.runtime_dir = Path(args.runtime_dir).expanduser()
        self.origin = args.origin.strip() or default_origin(self.runtime_dir)
        self.project_id = args.project.strip()
        self.drawing_id = args.drawing.strip()
        self.view_budget = float(args.view_budget)
        self.resolve_budget = float(args.resolve_budget)
        self.window_wait = float(args.window_wait)
        self.max_window = float(args.max_window)
        self.view_workers = max(1, int(args.view_workers))
        self.resolve_workers = max(1, int(args.resolve_workers))
        self.pace = max(0.0, float(args.pace))
        self.run_id = f"conc-bench-{uuid.uuid4().hex[:12]}"
        self.control = self._client("control", timeout=30.0)
        self.invoke_token = ""
        self.samples: list[dict[str, Any]] = []
        self._samples_lock = threading.Lock()
        self.stop = threading.Event()
        self.window: dict[str, Any] = {}
        self.notes: list[str] = []
        self.ledger_handle = ""
        self.object_refs: list[str] = []

    def _client(self, tag: str, *, timeout: float) -> BridgeClient:
        return BridgeClient(
            self.origin, timeout=timeout, request_id=f"{self.run_id}-{tag}")

    def _sample(self, kind: str, worker: str, started: float,
                duration_s: float, error: str | None,
                detail: Mapping[str, Any] | None = None) -> None:
        row: dict[str, Any] = {
            "kind": kind,
            "worker": worker,
            "ts": datetime.fromtimestamp(started, timezone.utc).isoformat(),
            "duration_ms": int(duration_s * 1000),
            "ok": error is None,
        }
        if error:
            row["error"] = error[:300]
        if detail:
            row["detail"] = dict(detail)
        with self._samples_lock:
            self.samples.append(row)

    # ---------- preflight ----------

    def preflight(self) -> dict[str, Any]:
        health = result_of(self.control.get("/health"))
        try:
            dev = result_of(self.control.get("/api/v1/dev/health"))
        except HttpStatusError as error:
            if error.status == 404:
                raise SystemExit(
                    "dev API disabled on target bridge; start it with CADH_DEV_API=1")
            raise
        projects = result_of(self.control.get("/api/v1/projects")).get("projects") or []
        known = [str(item.get("project_id")) for item in projects]
        if not self.project_id:
            if not known:
                raise SystemExit("no projects in catalog")
            self.project_id = known[0]
        elif self.project_id not in known:
            raise SystemExit(f"project {self.project_id!r} not in catalog {known}")
        sheets = result_of(self.control.get(
            f"/api/v1/projects/{quote(self.project_id)}/sheets")).get("sheets") or []
        if not self.drawing_id:
            if not sheets:
                raise SystemExit(f"project {self.project_id} has no sheets")
            self.drawing_id = str(sheets[0]["drawing_id"])
        self.invoke_token = load_invoke_token(self.runtime_dir)
        if not self.invoke_token:
            raise SystemExit(
                f"tool-invoke token not found under {self.runtime_dir}")
        return {
            "bridge_version": health.get("version"),
            "project_id": self.project_id,
            "drawing_id": self.drawing_id,
            "loaded_projects": dev.get("loaded_projects"),
        }

    # ---------- import window ----------

    def warmup_status(self) -> Mapping[str, Any]:
        return result_of(self.control.get(
            f"/api/v1/dev/warmup?project_id={quote(self.project_id)}"))

    def open_window(self) -> bool:
        before = self.warmup_status()
        state_before = ((before.get("building_model_import") or {}).get("state"))
        trigger = result_of(self.control.post(
            "/api/v1/dev/warmup", {"project_id": self.project_id}))
        self.window = {
            "state_before_trigger": state_before,
            "trigger_accepted": trigger.get("accepted"),
            "trigger_already_loaded": trigger.get("already_loaded"),
        }
        # Pre-create worker sessions while the runtime load is in flight:
        # session create blocks on hub.runtime, so these return right as the
        # load completes -- which is also when the import window opens -- and
        # no window time is spent on session setup.
        self._view_sessions: list[tuple[BridgeClient, str]] = []
        for index in range(1, self.view_workers + 1):
            client = self._client(f"view{index}", timeout=self.view_budget * 2)
            session_id = self._create_session(client, f"view{index}")
            self._view_sessions.append((client, session_id))
        deadline = time.monotonic() + self.window_wait
        opened_at: float | None = None
        while time.monotonic() < deadline:
            status = self.warmup_status()
            imports = status.get("building_model_import") or {}
            state = imports.get("state")
            if state == "running":
                opened_at = time.monotonic()
                break
            if state in ("ok", "error") and state_before != state:
                # Import finished (or failed) without an observable window.
                self.window["missed_final_state"] = state
                self.window["missed_status"] = imports.get("status")
                break
            if status.get("trigger_error"):
                self.window["trigger_error"] = status.get("trigger_error")
                break
            if (status.get("runtime_loaded")
                    and status.get("import_pending") is False
                    and not status.get("load_in_flight")
                    and state is None):
                self.window["not_pending"] = True
                break
            time.sleep(0.5)
        self.window["opened"] = opened_at is not None
        if opened_at is None:
            return False
        self.window["opened_ts"] = datetime.now(timezone.utc).isoformat()
        self._window_started = opened_at
        return True

    def monitor_window(self) -> None:
        """Poll until the import leaves "running", then stop the workers."""

        last: Mapping[str, Any] = {}
        while not self.stop.is_set():
            if time.monotonic() - self._window_started > self.max_window:
                self.window["closed_reason"] = "max_window_cap"
                break
            try:
                status = self.warmup_status()
            except Exception as error:  # noqa: BLE001 — monitor must not die
                self.notes.append(f"window monitor poll failed: {error}")
                time.sleep(1.0)
                continue
            last = status.get("building_model_import") or {}
            if last.get("state") != "running":
                self.window["closed_reason"] = f"import_state={last.get('state')}"
                break
            time.sleep(1.0)
        self.stop.set()
        self.window["closed_ts"] = datetime.now(timezone.utc).isoformat()
        self.window["duration_ms"] = int(
            (time.monotonic() - self._window_started) * 1000)
        self.window["import_final"] = {
            "state": last.get("state"),
            "status": last.get("status"),
            "duration_ms": last.get("duration_ms"),
            "accepted": last.get("accepted"),
            "rejected": last.get("rejected"),
            "skipped": last.get("skipped"),
            "error": last.get("error"),
        }

    # ---------- workers ----------

    def _create_session(self, client: BridgeClient, worker: str) -> str:
        started_wall = time.time()
        tick = time.monotonic()
        error: str | None = None
        session_id = ""
        try:
            created = result_of(client.post("/api/v1/sessions", {
                "project_id": self.project_id,
                "drawing_id": self.drawing_id,
                "provider": "scripted",
            }))
            session_id = str(created.get("session_id") or "")
            if not session_id:
                error = "session create returned no session_id"
        except Exception as exc:  # noqa: BLE001 — recorded as a failed sample
            error = f"{type(exc).__name__}: {exc}"
        self._sample("session.create", worker, started_wall,
                     time.monotonic() - tick, error)
        return session_id

    def _invoke(self, client: BridgeClient, session_id: str,
                capability_id: str, arguments: Mapping[str, Any]) -> str | None:
        """One tools/invoke call; returns an error string or None."""

        response = client.post("/api/v1/tools/invoke", {
            "capability_id": capability_id,
            "session_id": session_id,
            "arguments": dict(arguments),
        }, headers={"Authorization": f"Bearer {self.invoke_token}"})
        if not isinstance(response, Mapping) or not response.get("ok"):
            return f"transport error: {str(response)[:200]}"
        value = response.get("value")
        envelope = value if isinstance(value, Mapping) else {}
        error = envelope.get("error")
        if isinstance(error, Mapping) and error:
            return f"envelope error {error.get('code')}: {str(error.get('message'))[:150]}"
        return None

    def harvest_refs(self) -> None:
        """One fast in-window /dev/resolve doubles as sample and ref source.

        The optimized import window is short (~10s); a browse-based harvest
        would eat most of it, so refs come from resolve hits instead
        (object_revision_ref on every ledger hit).
        """

        client = self._client("harvest", timeout=self.resolve_budget * 1.5)
        started_wall = time.time()
        tick = time.monotonic()
        error: str | None = None
        try:
            resolved = result_of(client.post("/api/v1/dev/resolve", {
                "project_id": self.project_id,
                "drawing_id": self.drawing_id,
                "bbox": list(HUGE_BBOX),
                "limit": 50,
            }))
            refs: list[str] = []
            seen: set[str] = set()
            for hit in resolved.get("hits") or []:
                ref = str(hit.get("object_revision_ref") or "").strip()
                if ref and ref not in seen:
                    seen.add(ref)
                    refs.append(ref)
                handle = str(hit.get("handle") or "").strip()
                if handle and hit.get("source") == "ledger" and not self.ledger_handle:
                    self.ledger_handle = handle
            self.object_refs = refs
            if resolved.get("status") == "error":
                error = f"resolve status=error: {str(resolved)[:150]}"
        except Exception as exc:  # noqa: BLE001 — recorded as a failed sample
            error = f"{type(exc).__name__}: {exc}"
        self._sample(RESOLVE_KIND, "harvest", started_wall,
                     time.monotonic() - tick, error,
                     detail={"refs_harvested": len(self.object_refs)})

    def view_worker(self, index: int, client: BridgeClient, session_id: str) -> None:
        worker = f"view{index}"
        if not session_id:
            return
        refs = list(self.object_refs)
        turn = 0
        while not self.stop.is_set():
            # Rotate card -> properties -> browse: consecutive invoke
            # signatures always differ, so the repeat-guard never trips, and
            # the cheap calls sample first inside the short window. Workers
            # start at staggered slots so heavy browse calls do not dogpile.
            slot = (turn + index - 1) % 3
            if slot == 2 or not refs:
                kind, arguments = "view.object.browse", {}
            elif slot == 0:
                kind = "view.object.card"
                arguments = {"object_revision_ref": refs[turn % len(refs)]}
            else:
                kind = "view.object.properties"
                arguments = {"object_revision_ref": refs[(turn + 1) % len(refs)]}
            started_wall = time.time()
            tick = time.monotonic()
            try:
                error = self._invoke(client, session_id, kind, arguments)
            except Exception as exc:  # noqa: BLE001 — recorded as a failed sample
                error = f"{type(exc).__name__}: {exc}"
            self._sample(kind, worker, started_wall, time.monotonic() - tick, error)
            turn += 1
            if self.pace:
                self.stop.wait(self.pace)

    def resolve_worker(self, index: int) -> None:
        worker = f"resolve{index}"
        client = self._client(worker, timeout=self.resolve_budget * 1.5)
        turn = 0
        while not self.stop.is_set():
            slot = turn % 3
            if slot == 0:
                body: dict[str, Any] = {
                    "project_id": self.project_id,
                    "drawing_id": self.drawing_id,
                    "bbox": list(HUGE_BBOX),
                    "limit": 5 + (turn % 5),
                }
            elif slot == 1 and self.ledger_handle:
                body = {
                    "project_id": self.project_id,
                    "drawing_id": self.drawing_id,
                    "handle": self.ledger_handle,
                    "limit": 5 + (turn % 5),
                }
            else:
                body = {
                    "project_id": self.project_id,
                    "handle": MISS_PROBE_HANDLE,
                    "limit": 5 + (turn % 5),
                }
            started_wall = time.time()
            tick = time.monotonic()
            error: str | None = None
            try:
                resolved = result_of(client.post("/api/v1/dev/resolve", body))
                if resolved.get("status") == "error":
                    error = f"resolve status=error: {str(resolved)[:150]}"
                elif slot == 0 and not self.ledger_handle:
                    for hit in resolved.get("hits") or []:
                        handle = str(hit.get("handle") or "").strip()
                        if handle and hit.get("source") == "ledger":
                            self.ledger_handle = handle
                            break
            except Exception as exc:  # noqa: BLE001 — recorded as a failed sample
                error = f"{type(exc).__name__}: {exc}"
            self._sample(RESOLVE_KIND, worker, started_wall,
                         time.monotonic() - tick, error)
            turn += 1
            if self.pace:
                self.stop.wait(self.pace)

    # ---------- run + report ----------

    def run(self) -> dict[str, Any]:
        started_at = datetime.now(timezone.utc).isoformat()
        started = time.monotonic()
        preflight = self.preflight()
        window_opened = self.open_window()
        threads: list[threading.Thread] = []
        if window_opened:
            self.harvest_refs()
            monitor = threading.Thread(target=self.monitor_window, daemon=True)
            monitor.start()
            for index in range(1, self.resolve_workers + 1):
                threads.append(threading.Thread(
                    target=self.resolve_worker, args=(index,), daemon=True))
            for index, (client, session_id) in enumerate(self._view_sessions, start=1):
                threads.append(threading.Thread(
                    target=self.view_worker, args=(index, client, session_id),
                    daemon=True))
            for thread in threads:
                thread.start()
            monitor.join()
            for thread in threads:
                thread.join(timeout=max(self.view_budget, self.resolve_budget) * 2)
        return self.report(started_at, started, preflight, window_opened)

    def _aggregate(self, kind: str, budget: float | None) -> dict[str, Any]:
        rows = [row for row in self.samples if row["kind"] == kind]
        durations = sorted(row["duration_ms"] for row in rows)
        errors = [row for row in rows if not row["ok"]]
        detail: dict[str, Any] = {
            "count": len(rows),
            "errors": len(errors),
        }
        if durations:
            # Nearest-rank p95 on the zero-based index; correct for small n.
            p95_index = min(len(durations) - 1, round(0.95 * (len(durations) - 1)))
            detail.update({
                "min_ms": durations[0],
                "p50_ms": int(statistics.median(durations)),
                "p95_ms": durations[p95_index],
                "max_ms": durations[-1],
            })
        if errors:
            detail["first_error"] = errors[0].get("error")
        if budget is not None:
            budget_ms = int(budget * 1000)
            over = [d for d in durations if d >= budget_ms]
            detail["budget_ms"] = budget_ms
            detail["over_budget"] = len(over)
            if not rows:
                status, reason = FAIL, "no samples inside the import window"
            elif errors:
                status, reason = FAIL, f"{len(errors)} call(s) errored"
            elif over:
                status, reason = FAIL, (
                    f"{len(over)} call(s) breached the {budget:g}s budget "
                    f"(max {durations[-1]}ms)")
            else:
                status, reason = PASS, None
        else:
            status = PASS if rows and not errors else (FAIL if errors else SKIP)
            reason = detail.get("first_error") if errors else (
                None if rows else "no samples")
        row: dict[str, Any] = {"id": kind, "status": status, "detail": detail}
        if reason:
            row["reason" if status != FAIL else "error"] = reason
        row["duration_ms"] = sum(durations)
        row["ts"] = datetime.now(timezone.utc).isoformat()
        row["request_id"] = self.run_id
        return row

    def report(self, started_at: str, started: float,
               preflight: Mapping[str, Any], window_opened: bool) -> dict[str, Any]:
        scenarios: list[dict[str, Any]] = []
        window_row: dict[str, Any] = {
            "id": "import_window",
            "status": PASS if window_opened else FAIL,
            "detail": dict(self.window),
            "duration_ms": self.window.get("duration_ms", 0),
            "ts": datetime.now(timezone.utc).isoformat(),
            "request_id": self.run_id,
        }
        if not window_opened:
            if self.window.get("not_pending"):
                window_row["error"] = (
                    "import not pending: wipe building_model_import_signature "
                    "in the isolated project.json to create a window")
            elif self.window.get("trigger_error"):
                window_row["error"] = f"warmup trigger failed: {self.window['trigger_error']}"
            elif "missed_final_state" in self.window:
                window_row["error"] = (
                    f"import finished (state={self.window['missed_final_state']}) "
                    "before a running window was observed")
            else:
                window_row["error"] = "import window did not open in time"
        scenarios.append(window_row)
        scenarios.append(self._aggregate("session.create", None))
        for kind in VIEW_KINDS:
            scenarios.append(self._aggregate(kind, self.view_budget))
        scenarios.append(self._aggregate(RESOLVE_KIND, self.resolve_budget))
        totals = {PASS: 0, FAIL: 0, SKIP: 0}
        for row in scenarios:
            totals[row["status"]] += 1
        return {
            "schema_version": REPORT_SCHEMA_VERSION,
            "suite": SUITE,
            "ts": datetime.now(timezone.utc).isoformat(),
            "request_id": self.run_id,
            "ok": totals[FAIL] == 0,
            "status": PASS if totals[FAIL] == 0 else FAIL,
            "target": self.origin,
            "project_id": self.project_id,
            "drawing_id": self.drawing_id,
            "budgets": {
                "view_seconds": self.view_budget,
                "resolve_seconds": self.resolve_budget,
            },
            "workers": {
                "view": self.view_workers,
                "resolve": self.resolve_workers,
                "pace_seconds": self.pace,
            },
            "preflight": dict(preflight),
            "import_window": dict(self.window),
            "started_at": started_at,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "totals": totals,
            "scenarios": scenarios,
            "notes": list(self.notes),
            "samples": list(self.samples),
        }


def print_summary(report: Mapping[str, Any]) -> None:
    lines = [
        f"{SUITE} @ {report.get('target')}  project={report.get('project_id')} "
        f"window={((report.get('import_window') or {}).get('duration_ms'))}ms",
    ]
    for row in report.get("scenarios") or []:
        status = str(row.get("status"))
        detail = row.get("detail") or {}
        line = f"  [{status.upper()}] {row.get('id')}"
        if "count" in detail:
            line += (
                f"  n={detail.get('count')} p50={detail.get('p50_ms')}ms "
                f"p95={detail.get('p95_ms')}ms max={detail.get('max_ms')}ms")
            if "budget_ms" in detail:
                line += f" budget={detail.get('budget_ms')}ms"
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
    """Same dual-sink contract as backend-smoke (consumed via /dev/logs)."""

    log_dir.mkdir(parents=True, exist_ok=True)
    latest = log_dir / f"{SUITE}-latest.json"
    latest.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    base = {
        "suite": SUITE,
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
        detail = scenario.get("detail") or {}
        if "count" in detail:
            row["detail"] = {
                key: detail.get(key)
                for key in ("count", "errors", "p50_ms", "p95_ms", "max_ms",
                            "budget_ms", "over_budget")
                if key in detail
            }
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
            "window_ms": (report.get("import_window") or {}).get("duration_ms"),
        },
    })
    with (log_dir / f"{SUITE}.jsonl").open("a", encoding="utf-8") as sink:
        for row in rows:
            sink.write(json.dumps(row, ensure_ascii=False) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--origin", default="",
                        help="bridge origin (default: <runtime-dir>/desktop-bridge.json)")
    parser.add_argument("--runtime-dir", default=str(REPO_ROOT / ".runtime-bench"),
                        help="ISOLATED runtime dir (never the shared .runtime)")
    parser.add_argument("--project", default="", help="project_id (default: first in catalog)")
    parser.add_argument("--drawing", default="", help="drawing_id (default: first sheet)")
    parser.add_argument("--view-budget", type=float, default=10.0)
    parser.add_argument("--resolve-budget", type=float, default=30.0)
    parser.add_argument("--window-wait", type=float, default=240.0,
                        help="seconds to wait for the import window to open")
    parser.add_argument("--max-window", type=float, default=900.0,
                        help="safety cap on the sampling window")
    parser.add_argument("--view-workers", type=int, default=1,
                        help="1 = realistic profile (acceptance); >1 = stress profile")
    parser.add_argument("--resolve-workers", type=int, default=1)
    parser.add_argument("--pace", type=float, default=0.25,
                        help="seconds between calls per worker (sampling, not load)")
    parser.add_argument("--json", default="", help="also write the JSON report to this file")
    parser.add_argument("--log-dir", default="",
                        help="report sink directory (default: <runtime-dir>/logs)")
    parser.add_argument("--no-log-sink", action="store_true")
    args = parser.parse_args(argv)
    bench = Bench(args)
    report = bench.run()
    print_summary(report)
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.json:
        Path(args.json).expanduser().write_text(rendered + "\n", encoding="utf-8")
    if not args.no_log_sink:
        log_dir = Path(args.log_dir).expanduser() if args.log_dir \
            else bench.runtime_dir / "logs"
        try:
            write_log_sinks(report, log_dir)
        except OSError as error:
            print(f"log sink write failed: {error}", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
