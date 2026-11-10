"""Development-only test API: ``/api/v1/dev/*`` behind ``CADH_DEV_API=1``.

Endpoints (all JSON, loopback bridge only):

- ``GET  /api/v1/dev/health``   deep component status (bridge, dsh host,
  providers, loaded projects, resolve source cache counts).
- ``POST /api/v1/dev/resolve``  session-free ``ui.selection.resolve``
  passthrough for pick-chain regression (read-only). Accepts an injected
  ``snapshot`` (``active_object`` / ``selection_region``) so model calls that
  rely on display-state inheritance replay offline one-to-one; the response
  carries a ``tool_result`` envelope identical to the real capability.
- ``POST /api/v1/dev/smoke``    serial built-in smoke scenarios returning a
  structured JSON report (read-only; scripted session only). Includes the
  regression scenario library: axis / four ground-fact-kind fallbacks,
  grid-intersection adoption via snapshot inheritance, and the single-object
  3D chain (view.3d.readiness → view.render.request → ui.show_scene) through
  the real tools/invoke path.
- ``GET  /api/v1/dev/warmup``   read-only warmup probe for one project
  (runtime loaded? building-model import state? resolve cache warm?).
- ``POST /api/v1/dev/warmup``   trigger project warmup. NOT read-only: loads
  the project runtime, which schedules CH-2's background building-model
  import and resolve-source warmup (trigger + query only; no import logic
  lives here).
- ``GET  /api/v1/dev/sessions`` inspect sessions: list (optionally by
  project) or, with ``session_id``, the session's last N chat events.

When ``CADH_DEV_API`` is unset or falsy every ``/api/v1/dev/*`` path returns
404 exactly like an unknown route, so packaged builds expose nothing.

Read-only contract: nothing here writes Ground / Ledger / Commit. The smoke
session scenario creates one scripted chat session (session index files only)
and cancels it immediately after posting, so no real-model turn completes;
the 3D chain scenarios share one more scripted session that is never
prompted, and the render step writes only derived bundles under the
project's ``artifacts/render3d/``. ``POST /dev/warmup`` is the one
explicitly-write endpoint (imports/caches), equivalent to what the first
session on a project triggers anyway.
"""

from __future__ import annotations

import os
import threading
import time
import traceback
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from cdm_ir.vnext.desktop_bridge.catalog import check_token, list_projects, list_sheets
from cdm_ir.vnext.desktop_bridge.errors import BridgeError

DEV_API_ENV = "CADH_DEV_API"
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})

# Valid handle format (3-12 hex chars) that no real drawing is expected to
# use; drives the deterministic resolve-miss scenario.
MISS_PROBE_HANDLE = "FFFFFFFFFFFF"
# Whole-sheet region used to discover committed (ledger) handles.
HUGE_BBOX = (-1.0e12, -1.0e12, 1.0e12, 1.0e12)
SMOKE_PROMPT_TEXT = "后台冒烟测试：本消息用于验证会话链路，随后立即取消，请忽略。"
SMOKE_SESSION_POLL_SECONDS = 10.0
SMOKE_SESSION_POLL_INTERVAL = 0.5
GROUND_CANDIDATE_TRIES = 25
TERMINAL_SESSION_STATUSES = frozenset({"idle", "completed", "failed"})

SCENARIO_PASS = "pass"
SCENARIO_FAIL = "fail"
SCENARIO_SKIP = "skip"


class _SmokeSkip(Exception):
    """Scenario cannot run against this data set; reported as skip, not fail."""


def dev_api_enabled() -> bool:
    return os.environ.get(DEV_API_ENV, "").strip().casefold() in _TRUE_VALUES


def handle_dev_request(
    app: Any,
    method: str,
    parts: list[str],
    query: Mapping[str, list[str]],
    body: Any,
) -> tuple[int, dict[str, Any], str]:
    """Route ``/api/v1/dev/*``. Caller guarantees ``parts[0] == "dev"``."""

    path = "/api/v1/" + "/".join(parts)
    if not dev_api_enabled():
        raise BridgeError("not_found", f"unknown path: {path}")
    if method == "GET" and parts == ["dev", "health"]:
        return 200, {"ok": True, "result": dev_health(app)}, "application/json"
    if method == "POST" and parts == ["dev", "resolve"]:
        return 200, {"ok": True, "result": dev_resolve(app, _object(body))}, "application/json"
    if method == "POST" and parts == ["dev", "smoke"]:
        return 200, {"ok": True, "result": dev_smoke(app, _object(body))}, "application/json"
    if method == "GET" and parts == ["dev", "warmup"]:
        return 200, {
            "ok": True,
            "result": dev_warmup_status(app, _first(query, "project_id")),
        }, "application/json"
    if method == "POST" and parts == ["dev", "warmup"]:
        return 200, {"ok": True, "result": dev_warmup_trigger(app, _object(body))}, "application/json"
    if method == "GET" and parts == ["dev", "sessions"]:
        return 200, {
            "ok": True,
            "result": dev_sessions(
                app,
                project_id=_first(query, "project_id"),
                session_id=_first(query, "session_id"),
                tail=_first(query, "tail"),
            ),
        }, "application/json"
    raise BridgeError("not_found", f"unknown path: {path}")


def _first(query: Mapping[str, list[str]], name: str) -> str:
    values = query.get(name) or []
    return str(values[0]).strip() if values else ""


def dev_health(app: Any) -> dict[str, Any]:
    from cdm_ir.vnext import selection_resolve
    from cdm_ir.vnext.dsh_host import load_dsh_host_record, probe_dsh_host

    base = app.health()
    dsh_ok, dsh_reason = probe_dsh_host(app.hub.dsh_host())
    dsh_record = load_dsh_host_record(app.runtime_dir)
    with app.hub._lock:
        loaded_projects = sorted(app.hub._runtimes)
        session_count = len(app.hub._sessions)
    return {
        "service": base.get("service"),
        "version": base.get("version"),
        "python": base.get("python"),
        "bind": base.get("bind"),
        "outputs_dir": base.get("outputs_dir"),
        "runtime_dir": base.get("runtime_dir"),
        "matplotlib": base.get("matplotlib"),
        "agent_kernel": base.get("agent_kernel"),
        "dev_api": {"enabled": True, "env": DEV_API_ENV},
        "dsh_host": {
            "connected": dsh_ok,
            "reason": dsh_reason or None,
            "record": dsh_record,
        },
        "current_project": os.environ.get("CDM_DSH_PROJECT_ID", "").strip() or None,
        "loaded_projects": loaded_projects,
        "session_count": session_count,
        "building_model_imports": app.hub.building_model_import_status(),
        "resolve_warmups": app.hub.resolve_warmup_status(),
        "providers": base.get("providers"),
        "providers_health": app.providers_health(refresh=False),
        "resolve_source_cache": _resolve_cache_snapshot(selection_resolve),
    }


def _resolve_cache_snapshot(selection_resolve: Any) -> dict[str, Any]:
    """Counts per cached project key. Defensive: CH-2 owns that module."""

    cache = getattr(selection_resolve, "_SOURCE_CACHE", None)
    lock = getattr(selection_resolve, "_SOURCE_CACHE_LOCK", None)
    if not isinstance(cache, dict):
        return {"available": False, "entries": {}, "entry_count": 0}
    if lock is not None:
        with lock:
            snapshot = dict(cache)
    else:
        snapshot = dict(cache)
    entries: dict[str, Any] = {}
    for key, item in snapshot.items():
        try:
            fingerprint, facts, objects, bindings = item
        except (TypeError, ValueError):
            entries[str(key)] = {"unreadable": True}
            continue
        entries[str(key)] = {
            "facts": len(facts),
            "objects": len(objects),
            "bindings": len(bindings),
            "sources_fingerprint": list(fingerprint),
            "commits_fingerprint": list(fingerprint[:2]),
        }
    return {"available": True, "entries": entries, "entry_count": len(entries)}


def dev_resolve(app: Any, body: Mapping[str, Any]) -> dict[str, Any]:
    """Session-free ui.selection.resolve passthrough.

    Mirrors ``UiCapabilityPort._ui_selection_resolve``. By default the query
    is built with ``snapshot=None`` so regressions do not depend on hidden UI
    display state; passing ``snapshot`` (``{"active_object": {...}}`` and/or
    ``{"selection_region": {...}}``) injects exactly what the live display
    port would supply, replaying model calls one-to-one — e.g. handle+point
    without drawing_id inheriting the active pick's drawing.
    """

    project_id = check_token(str(body.get("project_id") or ""), kind="project_id")
    started = time.monotonic()
    payload = _resolve_for_project(app, project_id, body)
    payload["duration_ms"] = int((time.monotonic() - started) * 1000)
    return payload


def _resolve_for_project(
    app: Any,
    project_id: str,
    body: Mapping[str, Any],
) -> dict[str, Any]:
    from cdm_ir.vnext.selection_resolve import (
        DEFAULT_LIMIT,
        MISS_NO_SELECTION,
        cad_entity_id,
        load_compiler_objects,
        load_resolve_sources,
        query_from_snapshot,
        resolve_selection,
    )

    runtime = app.hub.runtime(project_id)
    handle = str(body.get("handle") or "").strip()
    object_id = str(body.get("object_id") or "").strip()
    drawing_id = str(body.get("drawing_id") or "").strip()
    if drawing_id:
        check_token(drawing_id, kind="drawing_id")
    bbox = body.get("bbox")
    if isinstance(bbox, (list, tuple)) and drawing_id:
        try:
            bbox = {
                "xmin": float(bbox[0]),
                "ymin": float(bbox[1]),
                "xmax": float(bbox[2]),
                "ymax": float(bbox[3]),
                "drawing_id": drawing_id,
            }
        except (IndexError, TypeError, ValueError) as error:
            raise BridgeError("bad_request", "bbox must be [xmin, ymin, xmax, ymax]") from error
    if handle and drawing_id and not object_id:
        object_id = cad_entity_id(drawing_id, handle)
    snapshot = body.get("snapshot")
    if snapshot is not None and not isinstance(snapshot, Mapping):
        raise BridgeError("bad_request", "snapshot must be a JSON object")
    query = query_from_snapshot(
        snapshot if isinstance(snapshot, Mapping) else None,
        handle=handle,
        object_id=object_id,
        bbox=bbox if isinstance(bbox, Mapping) else None,
        limit=body.get("limit", DEFAULT_LIMIT),
        project_ref=runtime.project_ref,
        building_object_id=str(body.get("building_object_id") or ""),
        building_object_ids=body.get("building_object_ids"),
        point=body.get("point"),
    )
    echo = {
        "handle": handle or None,
        "object_id": object_id or None,
        "drawing_id": drawing_id or None,
        "bbox": dict(bbox) if isinstance(bbox, Mapping) else bbox,
        "point": body.get("point"),
        "building_object_id": str(body.get("building_object_id") or "") or None,
        "snapshot_injected": isinstance(snapshot, Mapping),
    }
    if query is not None:
        # Surface what snapshot inheritance actually produced so pick-chain
        # regressions can assert on the effective query, not just the echo.
        echo["effective"] = {
            "handle": query.handle or None,
            "drawing_id": query.drawing_id or None,
            "point": list(query.point) if query.point is not None else None,
            "bbox": list(query.bbox) if query.bbox is not None else None,
            "building_object_ids": list(query.building_object_ids),
        }
    if query is None:
        return {
            "project_id": project_id,
            "project_ref": runtime.project_ref,
            "query": echo,
            "status": "empty",
            "hits": [],
            "miss_reason": MISS_NO_SELECTION,
            "truncated": False,
            "limit": DEFAULT_LIMIT,
            "sources": None,
            "tool_result": _tool_envelope(
                hits=[],
                miss_reason=MISS_NO_SELECTION,
                truncated=False,
                limit=DEFAULT_LIMIT,
                warnings=(),
            ),
        }
    facts, objects, bindings = load_resolve_sources(
        runtime.views, project_ref=runtime.project_ref,
    )
    compiler_ref = runtime._manifest_get("compiler_outputs_ref")
    compiler_objects = load_compiler_objects(compiler_ref)
    result = resolve_selection(
        query,
        facts=facts,
        objects=objects,
        bindings=bindings,
        compiler_objects=compiler_objects,
    )
    payload: dict[str, Any] = {
        "project_id": project_id,
        "project_ref": runtime.project_ref,
        "query": echo,
        "sources": {
            "facts": len(facts),
            "objects": len(objects),
            "bindings": len(bindings),
            "compiler_objects": len(compiler_objects),
        },
    }
    payload.update(result.as_dict())
    payload["tool_result"] = _tool_envelope(
        hits=[item.as_dict() for item in result.hits],
        miss_reason=result.miss_reason or None,
        truncated=result.truncated,
        limit=result.limit,
        warnings=(result.warning,) if result.warning else (),
    )
    return payload


def _tool_envelope(
    *,
    hits: list[dict[str, Any]],
    miss_reason: str | None,
    truncated: bool,
    limit: int,
    warnings: tuple[str, ...],
) -> dict[str, Any]:
    """Byte-for-byte shape of ``UiCapabilityPort._result`` for the resolve
    capability, so offline replays diff cleanly against real tool output."""

    payload: dict[str, Any] = {
        "capability_id": "ui.selection.resolve",
        "status": "ok",
        "reason_code": None,
        "warnings": list(warnings),
        "session_ref": None,
        "request_id": None,
        "opened_refs": [],
        "hits": hits,
    }
    if miss_reason:
        payload["miss_reason"] = miss_reason
    payload["truncated"] = truncated
    payload["limit"] = limit
    return payload


def dev_smoke(app: Any, body: Mapping[str, Any]) -> dict[str, Any]:
    """Serial built-in smoke scenarios. Read-only + one scripted session."""

    wanted = body.get("scenarios")
    include: frozenset[str] | None = None
    if isinstance(wanted, (list, tuple)) and wanted:
        include = frozenset(str(item) for item in wanted)
    prompt = body.get("prompt", True) is not False
    anchor = body.get("anchor")
    context: dict[str, Any] = {
        "project_id": str(body.get("project_id") or "").strip(),
        "drawing_id": str(body.get("drawing_id") or "").strip(),
        "prompt": prompt,
        # Optional pick anchor for the 3D chain: {"handle", "point",
        # "drawing_id"} pins the chain to one real pick (KZ1 on the real
        # data set) instead of the first grid-adopted column.
        "anchor": dict(anchor) if isinstance(anchor, Mapping) else None,
    }
    plan: list[tuple[str, Callable[[Any, dict[str, Any]], dict[str, Any]]]] = [
        ("providers_catalog", _scenario_providers),
        ("projects_catalog", _scenario_projects),
        ("sheets_catalog", _scenario_sheets),
        ("hit_index", _scenario_hit_index),
        ("resolve_miss", _scenario_resolve_miss),
        ("resolve_ledger_hit", _scenario_resolve_ledger),
        ("resolve_ground_hit", _scenario_resolve_ground),
        ("resolve_ground_axis", _scenario_ground_axis),
        ("resolve_ground_fact_kinds", _scenario_ground_fact_kinds),
        ("grid_adoption_snapshot", _scenario_grid_adoption),
        ("render_3d_readiness", _scenario_render3d_readiness),
        ("render_3d_request", _scenario_render3d_request),
        ("ui_show_scene_object", _scenario_show_scene_object),
        ("scripted_session_lifecycle", _scenario_session_lifecycle),
    ]
    started_at = datetime.now(timezone.utc).isoformat()
    started = time.monotonic()
    rows: list[dict[str, Any]] = []
    totals = {SCENARIO_PASS: 0, SCENARIO_FAIL: 0, SCENARIO_SKIP: 0}
    for scenario_id, runner in plan:
        if include is not None and scenario_id not in include:
            continue
        row = _run_scenario(scenario_id, runner, app, context)
        totals[row["status"]] += 1
        rows.append(row)
    return {
        "ok": totals[SCENARIO_FAIL] == 0,
        "status": SCENARIO_PASS if totals[SCENARIO_FAIL] == 0 else SCENARIO_FAIL,
        "started_at": started_at,
        "duration_ms": int((time.monotonic() - started) * 1000),
        "project_id": context.get("project_id") or None,
        "drawing_id": context.get("drawing_id") or None,
        "totals": dict(totals),
        "scenarios": rows,
    }


def _run_scenario(
    scenario_id: str,
    runner: Callable[[Any, dict[str, Any]], dict[str, Any]],
    app: Any,
    context: dict[str, Any],
) -> dict[str, Any]:
    started = time.monotonic()
    row: dict[str, Any] = {"id": scenario_id}
    try:
        detail = runner(app, context)
        row["status"] = SCENARIO_PASS
        row["detail"] = detail
    except _SmokeSkip as skip:
        row["status"] = SCENARIO_SKIP
        row["reason"] = str(skip)
    except Exception as error:  # noqa: BLE001 — smoke reports, never raises
        row["status"] = SCENARIO_FAIL
        row["error"] = f"{type(error).__name__}: {error}"
        row["traceback"] = traceback.format_exc(limit=4)
    row["duration_ms"] = int((time.monotonic() - started) * 1000)
    return row


def _scenario_providers(app: Any, context: dict[str, Any]) -> dict[str, Any]:
    del context
    catalog = app._provider_catalog()
    providers = list(catalog.get("providers") or [])
    if not providers:
        raise AssertionError("provider catalog is empty")
    return {
        "count": len(providers),
        "source": catalog.get("source"),
        "health_status": catalog.get("health_status"),
    }


def _scenario_projects(app: Any, context: dict[str, Any]) -> dict[str, Any]:
    prefer = {
        path.name for path in app.projects_root.iterdir() if path.is_dir()
    } if app.projects_root.is_dir() else set()
    catalog = list_projects(app.outputs_dir, prefer_ids=prefer)
    projects = list(catalog.get("projects") or [])
    if not projects:
        raise AssertionError("no projects under outputs_dir")
    if not context.get("project_id"):
        env_project = os.environ.get("CDM_DSH_PROJECT_ID", "").strip()
        known = {str(item.get("project_id")) for item in projects}
        context["project_id"] = (
            env_project if env_project in known else str(projects[0]["project_id"])
        )
    return {
        "count": len(projects),
        "picked_project_id": context["project_id"],
    }


def _scenario_sheets(app: Any, context: dict[str, Any]) -> dict[str, Any]:
    project_id = context.get("project_id")
    if not project_id:
        raise _SmokeSkip("no project available (projects_catalog did not run or found none)")
    catalog = list_sheets(app.outputs_dir, project_id)
    sheets = list(catalog.get("sheets") or [])
    if not sheets:
        raise AssertionError(f"project {project_id} has no sheets")
    if not context.get("drawing_id"):
        context["drawing_id"] = str(sheets[0]["drawing_id"])
    picked = next(
        (item for item in sheets if str(item.get("drawing_id")) == context["drawing_id"]),
        sheets[0],
    )
    context["default_kind"] = picked.get("default_kind")
    context["default_region_id"] = picked.get("default_region_id")
    return {
        "count": len(sheets),
        "picked_drawing_id": context["drawing_id"],
        "default_kind": picked.get("default_kind"),
        "default_region_id": picked.get("default_region_id"),
    }


def _scenario_hit_index(app: Any, context: dict[str, Any]) -> dict[str, Any]:
    from cdm_ir.vnext.desktop_bridge.hit_index import DEFAULT_DPI, get_hit_index

    project_id = context.get("project_id")
    drawing_id = context.get("drawing_id")
    if not project_id or not drawing_id:
        raise _SmokeSkip("no project/drawing available for hit-index")
    document = get_hit_index(
        outputs_dir=app.outputs_dir,
        cache_root=app.cache_root,
        project_id=project_id,
        drawing_id=drawing_id,
        kind=context.get("default_kind") or None,
        region_id=context.get("default_region_id") or None,
        dpi=DEFAULT_DPI,
    )
    entities = list(document.get("entities") or [])
    context["hit_index_entities"] = len(entities)
    return {
        "alignment": document.get("alignment"),
        "source": document.get("source"),
        "entity_count": len(entities),
    }


def _scenario_resolve_miss(app: Any, context: dict[str, Any]) -> dict[str, Any]:
    project_id = context.get("project_id")
    if not project_id:
        raise _SmokeSkip("no project available for resolve")
    payload = _resolve_for_project(app, project_id, {"handle": MISS_PROBE_HANDLE})
    if payload.get("status") != "empty" or payload.get("hits"):
        raise AssertionError(
            f"expected empty resolve for probe handle, got status={payload.get('status')!r} "
            f"hits={len(payload.get('hits') or [])}"
        )
    return {
        "probe_handle": MISS_PROBE_HANDLE,
        "miss_reason": payload.get("miss_reason"),
        "sources": payload.get("sources"),
    }


def _scenario_resolve_ledger(app: Any, context: dict[str, Any]) -> dict[str, Any]:
    project_id = context.get("project_id")
    drawing_id = context.get("drawing_id")
    if not project_id or not drawing_id:
        raise _SmokeSkip("no project/drawing available for resolve")
    region = _resolve_for_project(app, project_id, {
        "drawing_id": drawing_id,
        "bbox": list(HUGE_BBOX),
        "limit": 50,
    })
    ledger_handles = [
        str(hit.get("handle") or "")
        for hit in (region.get("hits") or [])
        if hit.get("source") == "ledger" and str(hit.get("handle") or "").strip()
    ]
    context["ledger_handles"] = set(ledger_handles)
    if not ledger_handles:
        raise _SmokeSkip(
            "no committed ledger object with a handle intersects the whole-sheet "
            f"region of {drawing_id} (region status={region.get('status')!r})"
        )
    handle = ledger_handles[0]
    verify = _resolve_for_project(app, project_id, {
        "handle": handle, "drawing_id": drawing_id,
    })
    hits = list(verify.get("hits") or [])
    if verify.get("status") != "ok" or not any(
        item.get("source") == "ledger" for item in hits
    ):
        raise AssertionError(
            f"handle {handle} did not resolve to a ledger hit "
            f"(status={verify.get('status')!r}, hits={len(hits)})"
        )
    primary = hits[0]
    revision_ref = str(primary.get("object_revision_ref") or "")
    if revision_ref:
        # Fallback anchor for the 3D chain scenarios when grid adoption
        # finds nothing on this data set.
        context.setdefault("ledger_revision_ref", revision_ref)
    return {
        "handle": handle,
        "hit_count": len(hits),
        "mapped_type": primary.get("mapped_type"),
        "object_revision_ref": primary.get("object_revision_ref"),
    }


def _scenario_resolve_ground(app: Any, context: dict[str, Any]) -> dict[str, Any]:
    from cdm_ir.vnext.selection_resolve import (
        GROUND_DISPLAY_FACT_KINDS,
        handles_from_value,
        load_resolve_sources,
    )

    project_id = context.get("project_id")
    if not project_id:
        raise _SmokeSkip("no project available for resolve")
    runtime = app.hub.runtime(project_id)
    facts, _objects, _bindings = load_resolve_sources(
        runtime.views, project_ref=runtime.project_ref,
    )
    exclude = set(context.get("ledger_handles") or ())
    candidates: list[str] = []
    seen: set[str] = set()
    for fact in facts:
        kind = str(getattr(fact, "fact_kind", "") or "")
        if kind not in GROUND_DISPLAY_FACT_KINDS:
            continue
        for handle in handles_from_value(getattr(fact, "value", None)):
            if handle in exclude or handle in seen:
                continue
            seen.add(handle)
            candidates.append(handle)
        if len(candidates) >= GROUND_CANDIDATE_TRIES:
            break
    if not candidates:
        raise _SmokeSkip("no ground display fact (axis/annotation family) cites a handle")
    tried = 0
    for handle in candidates[:GROUND_CANDIDATE_TRIES]:
        tried += 1
        verify = _resolve_for_project(app, project_id, {"handle": handle})
        hits = list(verify.get("hits") or [])
        ground_hit = next(
            (item for item in hits if item.get("source") == "ground_fact"), None,
        )
        if verify.get("status") == "ok" and ground_hit is not None:
            preview = ground_hit.get("preview") or {}
            return {
                "handle": handle,
                "tried": tried,
                "hit_count": len(hits),
                "fact_kind": preview.get("fact_kind"),
                "warning": verify.get("warning"),
            }
    raise AssertionError(
        f"none of {tried} ground-fact handle candidates resolved to a ground_fact hit"
    )


def _ground_candidates_by_kind(
    app: Any, project_id: str, kinds: frozenset[str] | set[str],
) -> dict[str, list[str]]:
    """Handles cited by ground display facts, grouped by fact kind."""

    from cdm_ir.vnext.selection_resolve import handles_from_value, load_resolve_sources

    runtime = app.hub.runtime(project_id)
    facts, _objects, _bindings = load_resolve_sources(
        runtime.views, project_ref=runtime.project_ref,
    )
    grouped: dict[str, list[str]] = {kind: [] for kind in kinds}
    seen: dict[str, set[str]] = {kind: set() for kind in kinds}
    for fact in facts:
        kind = str(getattr(fact, "fact_kind", "") or "")
        if kind not in grouped or len(grouped[kind]) >= GROUND_CANDIDATE_TRIES:
            continue
        for handle in handles_from_value(getattr(fact, "value", None)):
            if handle not in seen[kind]:
                seen[kind].add(handle)
                grouped[kind].append(handle)
    return grouped


def _scenario_ground_axis(app: Any, context: dict[str, Any]) -> dict[str, Any]:
    """Axis (grid line) picks must fall back to an axis_source ground hit."""

    project_id = context.get("project_id")
    if not project_id:
        raise _SmokeSkip("no project available for resolve")
    exclude = set(context.get("ledger_handles") or ())
    candidates = [
        handle
        for handle in _ground_candidates_by_kind(app, project_id, {"axis_source"})["axis_source"]
        if handle not in exclude
    ]
    if not candidates:
        raise _SmokeSkip("no axis_source ground fact cites a handle")
    tried = 0
    for handle in candidates[:GROUND_CANDIDATE_TRIES]:
        tried += 1
        verify = _resolve_for_project(app, project_id, {"handle": handle})
        axis_hit = next(
            (
                item for item in (verify.get("hits") or [])
                if item.get("source") == "ground_fact"
                and (item.get("preview") or {}).get("fact_kind") == "axis_source"
            ),
            None,
        )
        if verify.get("status") == "ok" and axis_hit is not None:
            preview = axis_hit.get("preview") or {}
            missing = [
                key for key in ("label", "family", "orientation", "drawing_id")
                if not preview.get(key)
            ]
            if missing:
                raise AssertionError(
                    f"axis preview missing {missing} for handle {handle}: {preview}"
                )
            if axis_hit.get("mapped_type") != "axis":
                raise AssertionError(
                    f"expected mapped_type=axis, got {axis_hit.get('mapped_type')}"
                )
            return {
                "handle": handle,
                "tried": tried,
                "axis_label": preview.get("label") or preview.get("title"),
                "family": preview.get("family"),
                "orientation": preview.get("orientation"),
                "drawing_id": preview.get("drawing_id"),
                "spacing": preview.get("spacing"),
                "warning": verify.get("warning"),
            }
    raise AssertionError(
        f"none of {tried} axis_source handle candidates resolved to an axis ground hit"
    )


def _scenario_ground_fact_kinds(app: Any, context: dict[str, Any]) -> dict[str, Any]:
    """Each ground display fallback family must resolve when the data has it.

    Kinds absent from the project are reported per-kind as skip; the scenario
    only fails when a kind has candidate handles that all refuse to resolve.
    """

    kinds = ("pingfa_mark", "annotation_group", "index_link", "schedule_row")
    project_id = context.get("project_id")
    if not project_id:
        raise _SmokeSkip("no project available for resolve")
    grouped = _ground_candidates_by_kind(app, project_id, set(kinds))
    exclude = set(context.get("ledger_handles") or ())
    per_kind: dict[str, dict[str, Any]] = {}
    failures: list[str] = []
    passes = 0
    for kind in kinds:
        candidates = [item for item in grouped[kind] if item not in exclude]
        if not candidates:
            per_kind[kind] = {"status": SCENARIO_SKIP, "reason": "no fact of this kind cites a handle"}
            continue
        tried = 0
        resolved: dict[str, Any] | None = None
        for handle in candidates[:GROUND_CANDIDATE_TRIES]:
            tried += 1
            verify = _resolve_for_project(app, project_id, {"handle": handle})
            hit = next(
                (
                    item for item in (verify.get("hits") or [])
                    if item.get("source") == "ground_fact"
                    and (item.get("preview") or {}).get("fact_kind") == kind
                ),
                None,
            )
            if verify.get("status") == "ok" and hit is not None:
                resolved = {
                    "status": SCENARIO_PASS,
                    "handle": handle,
                    "tried": tried,
                    "hit_count": len(verify.get("hits") or []),
                }
                break
        if resolved is not None:
            passes += 1
            per_kind[kind] = resolved
        else:
            failures.append(kind)
            per_kind[kind] = {"status": SCENARIO_FAIL, "tried": tried}
    if failures:
        raise AssertionError(
            f"ground fallback failed for kinds {failures}: "
            + repr({kind: per_kind[kind] for kind in failures})
        )
    if not passes:
        raise _SmokeSkip("project has no pingfa/annotation/index/schedule facts citing handles")
    return {"kinds": per_kind, "passed_kinds": passes}


def _scenario_grid_adoption(app: Any, context: dict[str, Any]) -> dict[str, Any]:
    """Model-style call: handle+point only, no drawing_id, snapshot injected.

    Replays the pick-chain where the model echoes just the picked handle (per
    the selection hint) plus a click point: query_from_snapshot must inherit the
    drawing from the snapshot's active pick, and the click at an axis
    intersection must adopt the committed column (adopted_via=grid_intersection).
    """

    from cdm_ir.vnext import selection_resolve as sr

    project_id = context.get("project_id")
    if not project_id:
        raise _SmokeSkip("no project available for resolve")
    fact_kind = getattr(sr, "_fact_kind", None)
    fact_value = getattr(sr, "_fact_value", None)
    fact_drawings = getattr(sr, "_fact_drawings", None)
    if not all((fact_kind, fact_value, fact_drawings)):
        raise _SmokeSkip("selection_resolve internals changed; cannot derive intersections")
    runtime = app.hub.runtime(project_id)
    facts, _objects, _bindings = sr.load_resolve_sources(
        runtime.views, project_ref=runtime.project_ref,
    )
    # Per drawing: label -> axis-line center coordinate, split by family.
    numeric: dict[str, dict[str, float]] = {}
    letter: dict[str, dict[str, float]] = {}
    for fact in facts:
        if fact_kind(fact) != "axis_source":
            continue
        value = fact_value(fact)
        if not isinstance(value, Mapping):
            continue
        label = str(value.get("label") or "").strip().lower()
        box = sr.bbox_from_value(value)
        if not label or box is None:
            continue
        family = str(value.get("family") or "")
        for drawing in fact_drawings(fact):
            if family == "numeric":
                numeric.setdefault(drawing, {})[label] = (box[0] + box[2]) / 2
            elif family == "letter":
                letter.setdefault(drawing, {})[label] = (box[1] + box[3]) / 2
    drawings = [item for item in numeric if item in letter]
    if not drawings:
        raise _SmokeSkip("no drawing has both numeric and letter axis facts")
    compiler_objects = sr.load_compiler_objects(runtime._manifest_get("compiler_outputs_ref"))
    tried = 0
    for obj in compiler_objects:
        if tried >= GROUND_CANDIDATE_TRIES:
            break
        if not isinstance(obj, Mapping):
            continue
        if str(obj.get("object_type") or "") not in sr.GRID_ADOPT_COMPILER_TYPES:
            continue
        grid = obj.get("grid_location")
        if not isinstance(grid, Mapping):
            continue
        key = str(grid.get("intersection_ref") or "").rsplit(":", 1)[-1].lower()
        if "-" not in key:
            continue
        scale = 1000.0 if str(grid.get("unit") or "m") == "m" else 1.0
        offset = grid.get("offset") if isinstance(grid.get("offset"), Mapping) else {}
        try:
            offset_x = float(offset.get("x") or 0.0) * scale
            offset_y = float(offset.get("y") or 0.0) * scale
        except (TypeError, ValueError):
            continue
        for drawing in drawings:
            anchor = None
            for v_label, v_pos in numeric[drawing].items():
                for h_label, h_pos in letter[drawing].items():
                    if f"{v_label}-{h_label}" == key:
                        anchor = (v_pos + offset_x, h_pos + offset_y)
                        break
                if anchor is not None:
                    break
            if anchor is None:
                continue
            tried += 1
            verify = _resolve_for_project(app, project_id, {
                "handle": MISS_PROBE_HANDLE,
                "point": list(anchor),
                # No drawing_id on purpose: it must come from the snapshot.
                "snapshot": {"active_object": {
                    "handle": MISS_PROBE_HANDLE,
                    "drawing_id": drawing,
                }},
            })
            hits = list(verify.get("hits") or [])
            adopted = next(
                (
                    item for item in hits
                    if (item.get("preview") or {}).get("adopted_via") == "grid_intersection"
                ),
                None,
            )
            effective = (verify.get("query") or {}).get("effective") or {}
            if verify.get("status") == "ok" and adopted is not None:
                if effective.get("drawing_id") != drawing:
                    raise AssertionError(
                        f"snapshot inheritance broken: effective drawing "
                        f"{effective.get('drawing_id')!r} != injected {drawing!r}"
                    )
                preview = adopted.get("preview") or {}
                revision_ref = str(adopted.get("object_revision_ref") or "")
                if revision_ref:
                    # The adopted column (KZ1 on the real data set) anchors
                    # the single-object 3D chain scenarios.
                    context["render3d_revision_ref"] = revision_ref
                return {
                    "drawing_id": drawing,
                    "intersection": preview.get("grid_intersection"),
                    "point": list(anchor),
                    "tried": tried,
                    "mapped_type": adopted.get("mapped_type"),
                    "mark": preview.get("mark"),
                    "hit_count": len(hits),
                    "inherited_drawing": effective.get("drawing_id"),
                }
            break
    if tried == 0:
        raise _SmokeSkip(
            "no ColumnRun compiler object matches an axis intersection of any drawing"
        )
    raise AssertionError(
        f"{tried} grid-intersection candidates did not adopt a committed column"
    )


def _smoke_invoke_session(app: Any, context: dict[str, Any]) -> str:
    """One scripted session shared by the tools/invoke smoke scenarios.

    Created lazily, never prompted (a session without turns consumes no
    model), and cached in the scenario context so the 3D chain exercises the
    same real tools/invoke path — schema validation, capability registry,
    envelope — as a live model call.
    """

    session_id = str(context.get("invoke_session_id") or "")
    if session_id:
        return session_id
    project_id = context.get("project_id")
    drawing_id = context.get("drawing_id")
    if not project_id or not drawing_id:
        raise _SmokeSkip("no project/drawing available for tools/invoke scenarios")
    created = app.hub.create_session({
        "project_id": project_id,
        "drawing_id": drawing_id,
        "provider": "scripted",
    })
    session_id = str(created.get("session_id") or "")
    if not session_id:
        raise AssertionError(f"scripted session was not created: {created!r}")
    context["invoke_session_id"] = session_id
    return session_id


def _invoke_tool(
    app: Any,
    context: dict[str, Any],
    capability_id: str,
    arguments: Mapping[str, Any],
) -> dict[str, Any]:
    """Invoke one capability through the real tools/invoke path.

    Returns the refined tool envelope (the transport's ``value`` key):
    ``status``/``summary``/``data``/``warnings``/``error``.
    """

    from cdm_ir.vnext.desktop_bridge.tool_invoke import invoke_capability

    result = invoke_capability(app.hub, {
        "capability_id": capability_id,
        "session_id": _smoke_invoke_session(app, context),
        "arguments": dict(arguments),
    })
    if result.get("is_error"):
        raise AssertionError(f"{capability_id} transport error: {result.get('error')!r}")
    value = result.get("value")
    if not isinstance(value, Mapping):
        raise AssertionError(f"{capability_id} returned no envelope: {result!r}")
    return dict(value)


def _envelope_data(envelope: Mapping[str, Any]) -> dict[str, Any]:
    data = envelope.get("data")
    return dict(data) if isinstance(data, Mapping) else {}


def _render3d_revision(app: Any, context: dict[str, Any]) -> str:
    """The single-object 3D chain target.

    Preference order: the explicit pick anchor from the smoke body (a real
    handle+point pick replayed through snapshot inheritance — KZ1 on the
    real data set), else the grid-adopted column, else any committed ledger
    hit found by the resolve scenarios. An anchor that fails to resolve is a
    hard failure, not a skip: the caller pinned it on purpose.
    """

    anchored = _render3d_anchor_revision(app, context)
    if anchored:
        return anchored
    revision = str(context.get("render3d_revision_ref") or "")
    if revision:
        return revision
    revision = str(context.get("ledger_revision_ref") or "")
    if revision:
        return revision
    raise _SmokeSkip(
        "no committed object available for the 3D chain (neither grid "
        "adoption nor a ledger hit yielded an object_revision_ref)"
    )


def _render3d_anchor_revision(app: Any, context: dict[str, Any]) -> str:
    anchor = context.get("anchor")
    if not isinstance(anchor, Mapping):
        return ""
    cached = str(context.get("render3d_anchor_revision") or "")
    if cached:
        return cached
    handle = str(anchor.get("handle") or "").strip()
    drawing = str(anchor.get("drawing_id") or "").strip() or str(
        context.get("drawing_id") or ""
    )
    if not handle or not drawing:
        raise AssertionError(
            "smoke anchor requires handle and drawing_id (drawing may come "
            f"from the suite context); got {dict(anchor)!r}"
        )
    body: dict[str, Any] = {
        "handle": handle,
        # No drawing_id on purpose: like the live model call, the drawing
        # must be inherited from the injected snapshot.
        "snapshot": {"active_object": {"handle": handle, "drawing_id": drawing}},
    }
    if anchor.get("point") is not None:
        body["point"] = anchor.get("point")
    verify = _resolve_for_project(app, context["project_id"], body)
    hits = list(verify.get("hits") or [])
    revision = str(hits[0].get("object_revision_ref") or "") if hits else ""
    if verify.get("status") != "ok" or not revision:
        raise AssertionError(
            f"pinned anchor handle={handle} drawing={drawing} did not resolve "
            f"to a committed object (status={verify.get('status')!r}, "
            f"hits={len(hits)}, miss_reason={verify.get('miss_reason')!r})"
        )
    context["render3d_anchor_revision"] = revision
    context["render3d_anchor_detail"] = {
        "handle": handle,
        "drawing_id": drawing,
        "point": anchor.get("point"),
        "primary_mark": (hits[0].get("preview") or {}).get("mark"),
        "mapped_type": hits[0].get("mapped_type"),
        "object_revision_ref": revision,
    }
    return revision


def _shower3d_renderer(app: Any, project_id: str) -> Any:
    from cdm_ir.vnext.render3d import Shower3DRenderer

    runtime = app.hub.runtime(project_id)
    return Shower3DRenderer(
        runtime.layout,
        view_service=runtime.views,
        outputs_root=runtime._manifest_get("compiler_outputs_ref"),
    )


def _scenario_render3d_readiness(app: Any, context: dict[str, Any]) -> dict[str, Any]:
    """view.3d.readiness must be non-blocked with no invalid_outline_content.

    building-model import facts carry only a bbox outline; descriptors accept
    bbox rectangles as closed outlines, so an imported object reads as ready
    or ghost (footprint_only). blocked — or the invalid_outline_content
    reason code in the warnings — is a regression of that acceptance.
    """

    revision = _render3d_revision(app, context)
    envelope = _invoke_tool(app, context, "view.3d.readiness", {
        "object_revision_ref": revision,
    })
    if envelope.get("status") == "error":
        raise AssertionError(f"view.3d.readiness failed: {envelope.get('error')!r}")
    data = _envelope_data(envelope)
    readiness = str(data.get("readiness") or data.get("view_status") or "")
    warnings = [str(item) for item in (envelope.get("warnings") or ())]
    if "invalid_outline_content" in warnings:
        raise AssertionError(
            f"3D readiness reports invalid_outline_content (bbox outline "
            f"acceptance regression): {warnings}"
        )
    if readiness not in {"ready", "ghost"}:
        raise AssertionError(
            f"3D readiness must be ready or ghost, got {readiness!r} "
            f"(reason_codes={warnings})"
        )
    context["render3d_ready_revision"] = revision
    detail: dict[str, Any] = {
        "object_revision_ref": revision,
        "readiness": readiness,
        "reason_codes": warnings,
    }
    if context.get("render3d_anchor_detail"):
        detail["anchor"] = context["render3d_anchor_detail"]
    return detail


def _scenario_render3d_request(app: Any, context: dict[str, Any]) -> dict[str, Any]:
    """view.render.request(3d, html) twice: completed + artifact + index.html.

    Two back-to-back samples separate the cold bundle build from the repeat
    build (acceptance metrics); each must finish inside the 10s capability
    timeout or the invoke returns an error envelope. Two identical calls stay
    under the repeat-guard limit (3), so no parameter jitter is needed.
    """

    revision = str(context.get("render3d_ready_revision") or "") or _render3d_revision(app, context)
    arguments = {
        "object_revision_ref": revision,
        "dimension": "3d",
        "format": "html",
    }
    samples: list[dict[str, Any]] = []
    artifact_ref = ""
    for label in ("cold", "repeat"):
        started = time.monotonic()
        envelope = _invoke_tool(app, context, "view.render.request", arguments)
        duration_ms = int((time.monotonic() - started) * 1000)
        data = _envelope_data(envelope)
        artifact_ref = str(data.get("artifact_ref") or "")
        if envelope.get("status") != "ok" or not artifact_ref.startswith("artifact:render3d:"):
            raise AssertionError(
                f"{label} 3D render did not complete: status={envelope.get('status')!r} "
                f"artifact_ref={artifact_ref!r} error={envelope.get('error')!r} "
                f"warnings={envelope.get('warnings')!r}"
            )
        samples.append({
            "label": label,
            "duration_ms": duration_ms,
            "view_status": data.get("view_status"),
            "artifact_ref": artifact_ref,
        })
    renderer = _shower3d_renderer(app, context["project_id"])
    if renderer.artifact_index(artifact_ref) is None:
        raise AssertionError(f"3D bundle index.html is missing for {artifact_ref}")
    detail: dict[str, Any] = {
        "object_revision_ref": revision,
        "artifact_ref": artifact_ref,
        "index_html": True,
        "cold_ms": samples[0]["duration_ms"],
        "repeat_ms": samples[1]["duration_ms"],
        "samples": samples,
    }
    mapping = renderer.resolve_object_ref({"object_revision_ref": revision})
    if mapping is not None:
        namespace, object_id = mapping
        detail["object_namespace"] = namespace
        detail["object_id"] = object_id
        context["render3d_scene_scope"] = f"object:{namespace}:{object_id}"
    context["render3d_artifact_ref"] = artifact_ref
    return detail


def _scenario_show_scene_object(app: Any, context: dict[str, Any]) -> dict[str, Any]:
    """ui.show_scene on the object scope produced by the 3D render.

    With no connected frontend the port answers blocked +
    frontend_not_connected before any display work; that is an environment
    property, not a defect, so it counts as pass and is recorded in the
    detail. A malformed artifact_ref must still fail as invalid_input even
    without a frontend — the input checks run before the subscriber check.
    """

    scene_scope = str(context.get("render3d_scene_scope") or "")
    artifact_ref = str(context.get("render3d_artifact_ref") or "")
    if not scene_scope or not artifact_ref:
        raise _SmokeSkip("3D render scenario did not yield a scene scope and artifact")
    envelope = _invoke_tool(app, context, "ui.show_scene", {
        "scene_scope": scene_scope,
        "artifact_ref": artifact_ref,
    })
    reason = str(_envelope_data(envelope).get("reason_code") or "")
    accepted = envelope.get("status") == "ok"
    if not accepted and reason != "frontend_not_connected":
        raise AssertionError(
            f"ui.show_scene neither accepted nor frontend_not_connected: "
            f"status={envelope.get('status')!r} reason={reason!r} "
            f"error={envelope.get('error')!r}"
        )
    bad = _invoke_tool(app, context, "ui.show_scene", {
        "scene_scope": scene_scope,
        "artifact_ref": "artifact:sheet-render:shower-2d@1.0.0:not-render3d",
    })
    bad_reason = str(_envelope_data(bad).get("reason_code") or "")
    if bad_reason != "invalid_input":
        raise AssertionError(
            f"malformed artifact_ref must fail invalid_input, got "
            f"status={bad.get('status')!r} reason={bad_reason!r}"
        )
    return {
        "scene_scope": scene_scope,
        "artifact_ref": artifact_ref,
        "accepted": accepted,
        "reason_code": reason or None,
        "negative_invalid_input": True,
    }


def _scenario_session_lifecycle(app: Any, context: dict[str, Any]) -> dict[str, Any]:
    project_id = context.get("project_id")
    drawing_id = context.get("drawing_id")
    if not project_id or not drawing_id:
        raise _SmokeSkip("no project/drawing available for a scripted session")
    detail: dict[str, Any] = {"provider": "scripted"}
    created = app.hub.create_session({
        "project_id": project_id,
        "drawing_id": drawing_id,
        "provider": "scripted",
    })
    session_id = str(created.get("session_id") or "")
    detail["session_id"] = session_id
    detail["created_status"] = created.get("status")
    posted = False
    if context.get("prompt", True):
        # The dsh sidecar has no scripted adapter: a prompt falls through to
        # its default (real) model. Cancel immediately so no turn completes.
        post = app.hub.post_message(session_id, {"text": SMOKE_PROMPT_TEXT})
        posted = True
        detail["turn_id"] = post.get("turn_id")
        detail["post_status"] = post.get("status")
    cancel = app.hub.cancel_session(session_id)
    detail["cancel_accepted"] = bool(cancel.get("accepted"))
    detail["prompted"] = posted
    deadline = time.monotonic() + SMOKE_SESSION_POLL_SECONDS
    final_status = ""
    polls = 0
    while time.monotonic() < deadline:
        polls += 1
        events = app.hub.events(session_id, 0)
        final_status = str(events.get("status") or "")
        if final_status in TERMINAL_SESSION_STATUSES:
            break
        time.sleep(SMOKE_SESSION_POLL_INTERVAL)
    detail["polls"] = polls
    detail["final_status"] = final_status
    if not detail["cancel_accepted"]:
        raise AssertionError("session.cancel was not accepted")
    if final_status not in TERMINAL_SESSION_STATUSES:
        raise AssertionError(
            f"session did not reach a terminal state within "
            f"{SMOKE_SESSION_POLL_SECONDS}s (last status={final_status!r})"
        )
    return detail


# In-flight async loads started by POST /dev/warmup, and the last error per
# project when such a load failed (memory-only, like the hub warmup state).
_WARMUP_TRIGGER_LOCK = threading.Lock()
_WARMUP_TRIGGER_INFLIGHT: set[str] = set()
_WARMUP_TRIGGER_ERRORS: dict[str, str] = {}


def dev_warmup_status(app: Any, project_id: str) -> dict[str, Any]:
    """Read-only warmup probe: loads nothing, imports nothing."""

    from cdm_ir.vnext import selection_resolve

    project_id = check_token(project_id, kind="project_id")
    hub = app.hub
    with hub._lock:
        runtime = hub._runtimes.get(project_id)
        warmup_keys = sorted(
            key for key in getattr(hub, "_warmup_keys", ())
            if str(key).startswith(f"{project_id}:")
        )
    with _WARMUP_TRIGGER_LOCK:
        load_in_flight = project_id in _WARMUP_TRIGGER_INFLIGHT
        trigger_error = _WARMUP_TRIGGER_ERRORS.get(project_id)
    payload: dict[str, Any] = {
        "project_id": project_id,
        "runtime_loaded": runtime is not None,
        "load_in_flight": load_in_flight,
        "building_model_import": hub.building_model_import_status().get(project_id),
        "resolve_warmup_scheduled": bool(warmup_keys),
        "import_pending": None,
        "resolve_cache": {"cached": False},
    }
    if trigger_error:
        payload["trigger_error"] = trigger_error
    if runtime is None:
        return payload
    try:
        payload["import_pending"] = bool(runtime.building_model_import_pending())
    except Exception as error:  # probe must stay side-effect free and non-fatal
        payload["import_pending"] = None
        payload["import_pending_error"] = f"{type(error).__name__}: {error}"
    cache = _resolve_cache_snapshot(selection_resolve)
    entry = (cache.get("entries") or {}).get(str(runtime.project_ref))
    if entry:
        payload["resolve_cache"] = {"cached": True, "key": str(runtime.project_ref), **entry}
    return payload


def dev_warmup_trigger(app: Any, body: Mapping[str, Any]) -> dict[str, Any]:
    """Trigger warmup for one project. NOT read-only.

    Delegates entirely to the product path (CH-2's cold-start work): loading
    the runtime schedules the background building-model import and the
    resolve-source warmup thread; ``hub.runtime`` is idempotent and dedupes
    concurrent loads. No import logic is duplicated here.

    A cold ``hub.runtime`` open can take tens of seconds, so the POST does
    not block on it: the load runs on a daemon thread and the response comes
    back immediately with ``accepted``. Poll ``GET /dev/warmup`` for
    progress; a failed load surfaces there as ``trigger_error``.
    """

    project_id = check_token(str(body.get("project_id") or ""), kind="project_id")
    hub = app.hub
    with hub._lock:
        already_loaded = project_id in hub._runtimes
    if already_loaded:
        # Cheap: returns the cached runtime and re-schedules the background
        # import/warmup probes, which skip themselves when already fresh.
        hub.runtime(project_id)
        return {
            "project_id": project_id,
            "accepted": True,
            "already_loaded": True,
            "load_started": False,
            "status": dev_warmup_status(app, project_id),
        }
    with _WARMUP_TRIGGER_LOCK:
        load_started = project_id not in _WARMUP_TRIGGER_INFLIGHT
        if load_started:
            _WARMUP_TRIGGER_INFLIGHT.add(project_id)
            _WARMUP_TRIGGER_ERRORS.pop(project_id, None)
    if load_started:
        def _load() -> None:
            try:
                hub.runtime(project_id)
            except Exception as error:  # surface via GET, never crash the thread
                with _WARMUP_TRIGGER_LOCK:
                    _WARMUP_TRIGGER_ERRORS[project_id] = f"{type(error).__name__}: {error}"
            finally:
                with _WARMUP_TRIGGER_LOCK:
                    _WARMUP_TRIGGER_INFLIGHT.discard(project_id)

        threading.Thread(
            target=_load, name=f"dev-warmup-{project_id}", daemon=True,
        ).start()
    return {
        "project_id": project_id,
        "accepted": True,
        "already_loaded": False,
        "load_started": load_started,
        "status": dev_warmup_status(app, project_id),
    }


def dev_sessions(
    app: Any,
    *,
    project_id: str = "",
    session_id: str = "",
    tail: str = "",
) -> dict[str, Any]:
    """Session inspection: list live+persisted sessions, or one session's tail."""

    hub = app.hub
    tail_count = 20
    if tail:
        try:
            tail_count = max(1, min(200, int(tail)))
        except ValueError as error:
            raise BridgeError("bad_request", "tail must be an integer") from error
    if session_id:
        session = hub.get(session_id)
        events = hub.events(session_id, 0)
        chat_items = list(events.get("chat_items") or [])
        return {
            "session": hub._summary(session),
            "kernel": session.kernel,
            "dsh_session_id": session.dsh_session_id or None,
            "status": events.get("status"),
            "stop_reason": events.get("stop_reason"),
            "head_sequence": events.get("head_sequence"),
            "chat_item_count": len(chat_items),
            "chat_items": chat_items[-tail_count:],
        }
    if project_id:
        check_token(project_id, kind="project_id")
    with hub._lock:
        memory = list(hub._sessions.values())
    active = []
    for session in memory:
        if project_id and session.project_id != project_id:
            continue
        active.append({
            "session_id": session.session_id,
            "project_id": session.project_id,
            "drawing_id": session.drawing_id,
            "provider": session.provider,
            "kind": session.kind,
            "kernel": session.kernel,
            "dsh_session_id": session.dsh_session_id or None,
            "status": session.status,
            "created_at": session.created_at,
            "updated_at": session.updated_at,
            "turn_count": len(session.turns),
            "title": session.title,
        })
    active.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    listing = hub.list_sessions(project_id=project_id or None)
    sessions = list(listing.get("sessions") or [])
    return {
        "active_count": len(active),
        "active": active,
        "session_count": len(sessions),
        "sessions": sessions,
    }


def _object(body: Any) -> dict[str, Any]:
    if body is None:
        return {}
    if not isinstance(body, Mapping):
        raise BridgeError("bad_request", "JSON object body required")
    return dict(body)
