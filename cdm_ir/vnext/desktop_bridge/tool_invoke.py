"""POST /api/v1/tools/invoke: server-assembled capability envelope for dsh tools."""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.capabilities.catalog import APPROVED_GROUND_WRITERS
from cdm_ir.capabilities.context import CapabilityContext
from cdm_ir.capabilities.envelope import from_executor_payload, from_runtime_denied, wrap_error
from cdm_ir.capabilities.models import GroundedAction, ToolCallRequest
from cdm_ir.capabilities.runtime import ToolRuntimeDenied
from cdm_ir.ground.index import indexed_ground_bytes, update_ground_index
from cdm_ir.ground.index.sqlite_index import canonical_drawing_ref, drawing_key
from cdm_ir.harness.admission import (
    REPEATED_IDENTICAL_CALL_LIMIT,
    REPEATED_IDENTICAL_CALL_MESSAGE,
    asks_same_call_again,
    tool_call_signature,
)
from cdm_ir.harness.runtime import extract_fact_refs, is_fact_ref
from cdm_ir.kernel import RecordScope, canonical_hash
from cdm_ir.harness.contracts import restore_capability_id
from cdm_ir.vnext.desktop_bridge.errors import BridgeError
from cdm_ir.vnext.desktop_bridge.sessions import (
    EMPTY_FACT_REF,
    SessionHub,
    _capability_registry,
)
from cdm_ir.vnext.logging_setup import emit_trace, trace_enabled
from cdm_ir.vnext.ports import CapabilityToolPort

logger = logging.getLogger(__name__)

# Envelope error codes that always land in bridge-app.log regardless of any
# debug switch (tool failures must be recorded unconditionally). Model-guidance
# outcomes (invalid_args / not_found / repeated_identical_call) stay TRACE-only
# to keep the app log readable.
ALWAYS_LOG_ERROR_CODES = frozenset({"internal", "tool_failed", "not_authorized"})

TOOL_INVOKE_TOKEN_HEADER = "X-CDM-Tool-Invoke-Token"
TOOL_INVOKE_TOKEN_FILENAME = "tool-invoke-token"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})
# Transport/auth only. Capability semantics use the model envelope (HTTP 200).
INVOKE_ERROR_CODES = frozenset({
    "not_authorized",
})
FORBIDDEN_INVOKE_SEGMENTS = frozenset({
    "commit", "shell", "bash", "python", "pwsh", "fs", "run_code",
})
ADMIN_DISPOSITIONS = frozenset({"admin", "internal"})
# These report a fact ref missing from Ground per ref in their own result, so
# one bad ref must not fail the whole call here.
PER_REF_FACT_CHECK_CAPABILITIES = frozenset({
    "review.findings.record",
    "extract.column_extractor",
    "extract.slab_extractor",
    "assist.resolve",
})
INDEX_NOT_REFRESHED_WARNING = (
    "index_not_refreshed：Ground 索引这次没有刷新成功，本次返回的 fact_ref 在之后的调用里"
    "可能被判为不在 Ground；再调用任一写 Ground 的工具会重试刷新，之后再引用。"
)
INDEX_REBUILD_REQUIRED_WARNING = (
    "index_rebuild_required：Ground 索引需要整库重建，工具调用里不做；重建前本次返回的 fact_ref "
    "可能被判为不在 Ground，不要引用，如实告诉用户索引待重建。"
)
RUNTIME_HASH = canonical_hash({"runtime": "desktop-tool-invoke@1.0.0"})


def generate_tool_invoke_token() -> str:
    return secrets.token_urlsafe(32)


def tool_invoke_token_path(runtime_dir: Path) -> Path:
    return Path(runtime_dir).expanduser() / TOOL_INVOKE_TOKEN_FILENAME


def persist_tool_invoke_token(runtime_dir: Path, token: str) -> Path:
    path = tool_invoke_token_path(runtime_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(token).strip() + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def load_persisted_tool_invoke_token(runtime_dir: Path) -> str:
    path = tool_invoke_token_path(runtime_dir)
    if path.is_file():
        try:
            token = path.read_text(encoding="utf-8").strip()
        except OSError:
            token = ""
        if token:
            return token
    bridge = Path(runtime_dir).expanduser() / "desktop-bridge.json"
    if not bridge.is_file():
        return ""
    try:
        payload = json.loads(bridge.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if not isinstance(payload, Mapping):
        return ""
    token = str(payload.get("tool_invoke_token") or "").strip()
    if token:
        persist_tool_invoke_token(runtime_dir, token)
    return token


def resolve_tool_invoke_token(runtime_dir: Path) -> str:
    """Reuse the invoke token across Python bridge restarts.

    cad-tools reads `desktop-bridge.json` once at sidecar start. Minting a new
    token on every `BridgeApp` boot 401s invoke against a still-live sidecar
    (期 1 leftover). Persist under `.runtime/tool-invoke-token` and, if that
    file is missing, adopt a token already written to desktop-bridge.json.

    Always reuse when a token exists. Do not rotate just because the sidecar
    looks down — host.describe / pid checks are racy, and a live sidecar may
    still be holding the old value. A fresh sidecar re-reads the same file.
    """

    existing = load_persisted_tool_invoke_token(runtime_dir)
    if existing:
        return existing
    token = generate_tool_invoke_token()
    persist_tool_invoke_token(runtime_dir, token)
    return token


def authorize_tool_invoke(
    client_host: str | None,
    headers: Mapping[str, str] | None,
    expected_token: str,
) -> str | None:
    """Return an error message when the invoke caller is not authorized."""

    host = str(client_host or "").strip()
    if host not in LOOPBACK_HOSTS:
        return "tool invoke is loopback-only"
    if not str(expected_token or "").strip():
        return "tool invoke token is not configured"
    provided = _header_token(headers)
    if not provided:
        return "tool invoke token is required"
    if not _tokens_match(provided, expected_token):
        return "tool invoke token is invalid"
    return None


def invoke_ok(value: Mapping[str, Any], warnings: list[str] | None = None) -> dict[str, Any]:
    return {
        "ok": True,
        "is_error": False,
        "value": dict(value),
        "warnings": list(warnings or []),
    }


def invoke_error(code: str, message: str) -> dict[str, Any]:
    mapped = code if code in INVOKE_ERROR_CODES else "tool_failed"
    return {
        "ok": True,
        "is_error": True,
        "error": {"code": mapped, "message": str(message)},
    }


def signature(capability_id: str, arguments: Mapping[str, Any] | None, *, drawing: str | None = None) -> str:
    """The repeat guard's key of a call, made from the arguments as sent (before any trimming).

    ``drawing`` is the one reads look at: the same call on another drawing is no repeat.
    """

    key = tool_call_signature(capability_id, arguments)
    return key if drawing is None else f"{key}@{drawing}"


class InvokeRepeatGuard:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last: dict[str, tuple[str, int]] = {}

    def is_repeated(
        self, session_id: str, call: str, arguments: Mapping[str, Any] | None = None,
        *, drawing: str | None = None,
    ) -> bool:
        """``call`` is the call's :func:`signature`, or its capability id when ``arguments`` are given."""

        key = call if arguments is None else signature(call, arguments, drawing=drawing)
        with self._lock:
            last, count = self._last.get(session_id, ("", 0))
            count = count + 1 if last == key else 1
            self._last[session_id] = (key, count)
            return count >= REPEATED_IDENTICAL_CALL_LIMIT

    def note_result(self, session_id: str, key: str, result: Any) -> None:
        """A result that asks for the same call again makes that call a poll: its count starts over.

        ``key`` must be the one :meth:`is_repeated` counted.
        """

        if not asks_same_call_again(result):
            return
        with self._lock:
            if self._last.get(session_id, ("", 0))[0] == key:
                self._last[session_id] = (key, 0)


_REPEAT = InvokeRepeatGuard()


def invoke_capability(
    hub: SessionHub,
    body: Mapping[str, Any],
    *,
    repeat_guard: InvokeRepeatGuard | None = None,
) -> dict[str, Any]:
    """Observability wrapper around the invoke pipeline (phase 3).

    Times every call, WARNs unconditionally on genuine tool failures with
    capability context, and emits one TRACE record per call to debug.jsonl
    when the "tools" switch is on. Logic lives in _invoke_capability_impl.
    """

    started = time.perf_counter()
    request = body if isinstance(body, Mapping) else {}
    capability_id = str(request.get("capability_id") or "").strip()
    session_id = str(
        request.get("session_id") or request.get("dsh_session_id") or "",
    ).strip()
    from_dsh = bool(str(request.get("dsh_call_id") or "").strip())
    try:
        result = _invoke_capability_impl(hub, body, repeat_guard=repeat_guard)
    except Exception:
        duration_ms = (time.perf_counter() - started) * 1000.0
        logger.exception(
            "tools/invoke %s crashed after %.0fms (session=%s)",
            capability_id or "<missing>", duration_ms, session_id or "-",
        )
        raise
    duration_ms = (time.perf_counter() - started) * 1000.0
    value = result.get("value") if isinstance(result, Mapping) else None
    error = value.get("error") if isinstance(value, Mapping) else None
    error = error if isinstance(error, Mapping) else None
    code = str(error.get("code") or "") if error else ""
    if code in ALWAYS_LOG_ERROR_CODES:
        logger.warning(
            "tools/invoke %s failed code=%s after %.0fms (session=%s): %s",
            capability_id or "<missing>", code, duration_ms, session_id or "-",
            error.get("message") if error else "",
        )
    if trace_enabled("tools"):
        emit_trace(
            "tools", "invoke",
            capability_id=capability_id or None,
            session_id=session_id or None,
            origin="dsh" if from_dsh else "http",
            arguments=request.get("arguments"),
            duration_ms=round(duration_ms, 2),
            status="error" if error else "ok",
            error=dict(error) if error else None,
        )
    if error and from_dsh and trace_enabled("dsh"):
        # The dsh switch surfaces sidecar-originated tool errors specifically.
        emit_trace(
            "dsh", "tool_error",
            capability_id=capability_id or None,
            session_id=session_id or None,
            code=code or None,
            message=error.get("message"),
            duration_ms=round(duration_ms, 2),
        )
    return result


def _invoke_capability_impl(
    hub: SessionHub,
    body: Mapping[str, Any],
    *,
    repeat_guard: InvokeRepeatGuard | None = None,
) -> dict[str, Any]:
    capability_id = restore_capability_id(str(body.get("capability_id") or "").strip())
    if not capability_id:
        return invoke_ok(wrap_error(
            "unknown", "invalid_args", "缺少 capability_id。",
            recovery_hint="请求必须带 capability_id，例如 ground.search_text。",
        ))
    raw_arguments = body.get("arguments")
    if raw_arguments is None:
        arguments: dict[str, Any] = {}
    elif isinstance(raw_arguments, Mapping):
        arguments = dict(raw_arguments)
    else:
        return invoke_ok(wrap_error(
            capability_id, "invalid_args", "arguments 必须是对象。",
            recovery_hint="把 arguments 改成 JSON 对象。",
        ))
    if _forbidden_capability(capability_id):
        return invoke_ok(wrap_error(
            capability_id, "not_authorized", f"能力不可调用：{capability_id}。",
            recovery_hint="不要再调此工具。改用宪法内能力。",
        ))
    session_id = str(body.get("session_id") or "").strip()
    dsh_session_id = str(body.get("dsh_session_id") or "").strip()
    if not session_id:
        session_id = dsh_session_id
    if not session_id:
        return invoke_ok(wrap_error(
            capability_id, "invalid_args", "缺少 session_id。",
            recovery_hint="先创建会话，再带 session_id 调用。",
        ))
    try:
        session = hub.get(session_id)
    except BridgeError as error:
        if error.code != "not_found" or not dsh_session_id or dsh_session_id == session_id:
            if error.code == "not_found":
                return invoke_ok(wrap_error(
                    capability_id, "not_found", error.message,
                    recovery_hint="先 POST /sessions 创建会话，使用返回的 session_id。",
                ))
            raise
        try:
            session = hub.get(dsh_session_id)
        except BridgeError as retry_error:
            if retry_error.code == "not_found":
                return invoke_ok(wrap_error(
                    capability_id, "not_found", retry_error.message,
                    recovery_hint="先 POST /sessions 创建会话，使用返回的 session_id。",
                ))
            raise
    display = hub.display.port()
    read_drawing = drawing_key(_canvas_drawing_id(display, session.project_id) or session.drawing_id)
    guard = repeat_guard or _REPEAT
    call_key = signature(capability_id, arguments, drawing=read_drawing)
    if guard.is_repeated(session.session_id, call_key):
        return invoke_ok(wrap_error(
            capability_id, "repeated_identical_call", REPEATED_IDENTICAL_CALL_MESSAGE,
            recovery_hint="结果已在上下文，请引用已有 toolresult，换参数或换工具。",
        ))
    runtime = hub.runtime(session.project_id)
    registry = _capability_registry(runtime, display)
    spec = next(
        (item for item in registry.catalog() if item.capability_id == capability_id),
        None,
    )
    if spec is None:
        return invoke_ok(wrap_error(
            capability_id, "not_authorized", f"未知能力：{capability_id}。",
            recovery_hint="不要再调此工具。改用宪法内能力。",
        ))
    if registry.disposition(capability_id) in ADMIN_DISPOSITIONS:
        return invoke_ok(wrap_error(
            capability_id, "not_authorized", f"能力不可调用：{capability_id}。",
            recovery_hint="不要再调此工具。改用宪法内能力。",
        ))
    action_id = str(body.get("dsh_call_id") or "").strip() or (
        f"invoke:{session.session_id}:{secrets.token_hex(8)}"
    )
    goal = session.turns[-1].text if session.turns else f"invoke {capability_id}"
    skill_ref = session.skill_ids[-1] if session.skill_ids else "constitution.grounded"
    scope = RecordScope(
        project_ref=session.project_ref,
        drawing_ref=canonical_drawing_ref(session.drawing_id),
        sheet_ref=session.sheet_ref,
        discipline=session.disciplines[0] if session.disciplines else None,
    )
    read_scope = RecordScope(
        project_ref=session.project_ref, drawing_ref=canonical_drawing_ref(read_drawing),
    )
    index = runtime.ground_index() if runtime.layout.ground_index.is_file() else None
    if capability_id in PER_REF_FACT_CHECK_CAPABILITIES:
        arguments = _trim_fact_refs(arguments)
    allowed_refs, missing_refs = _resolve_fact_refs(index, arguments)
    if missing_refs and capability_id in PER_REF_FACT_CHECK_CAPABILITIES:
        allowed_refs = tuple(sorted({*allowed_refs, *missing_refs}))
        missing_refs = []
    if missing_refs:
        shown = ", ".join(missing_refs[:5])
        return invoke_ok(wrap_error(
            capability_id, "not_found",
            f"fact_ref 不在 Ground：{shown}。",
            recovery_hint="引用只能来自工具返回的 refs。先用 ground.search_text 或 ground.query 检索，再引用其结果。",
            details={"missing_fact_refs": missing_refs[:20]},
        ))
    context_hash = canonical_hash({
        "session_id": session.session_id,
        "capability_id": capability_id,
        "action_id": action_id,
    })
    skill_hash = canonical_hash({"skill_ref": skill_ref})
    envelope = ToolCallRequest(
        action_id=action_id,
        capability_id=capability_id,
        capability_version=spec.version,
        goal_ref=goal,
        skill_ref=skill_ref,
        scope_refs=tuple(str(item) for item in scope.to_record().values() if item),
        allowed_fact_refs=allowed_refs,
        context_snapshot_hash=context_hash,
        arguments=arguments,
        permission_header_hash="",
    )
    action = GroundedAction(
        action_id=action_id,
        goal=goal,
        capability_id=capability_id,
        capability_version=spec.version,
        parameters=arguments,
        scope=scope,
        allowed_fact_refs=allowed_refs,
        allowed_object_types=session.allowed_object_types,
        allowed_properties=(),
        required_validators=spec.validators,
        skill_ref=skill_ref,
        skill_content_hash=skill_hash,
        context_snapshot_hash=context_hash,
        schema_content_hashes=(
            canonical_hash({
                "input_schema": spec.input_schema,
                "output_schema": spec.output_schema,
            }),
        ),
        model_version_hash=RUNTIME_HASH,
        permission_header_hash="",
        session_ref=session.session_id,
    )
    port = CapabilityToolPort(
        registry,
        store=runtime.ground,
        index=index,
        workspace_store=runtime.workspace,
    )
    writer = None
    if spec.capability_id in APPROVED_GROUND_WRITERS:
        from cdm_ir.capabilities.ground_writer import CapabilityGroundWriter

        writer = CapabilityGroundWriter(runtime.ground, spec)
    bound = CapabilityContext(
        spec=spec,
        action=action,
        request=envelope,
        scope=scope,
        allowed_fact_refs=allowed_refs,
        session_ref=session.session_id,
        writer=writer,
        index=index,
        read_scope=read_scope,
    )
    try:
        record = port.runtime.execute(action, bound)
    except ToolRuntimeDenied as error:
        result = from_runtime_denied(error, capability_id, input_schema=spec.input_schema)
    except Exception as error:
        # Unconditional full error chain: the envelope only carries the type,
        # so without this line a tool crash was undiagnosable from logs.
        logger.exception(
            "tools/invoke %s execution raised (session=%s, action=%s)",
            capability_id, session.session_id, action_id,
        )
        result = wrap_error(
            capability_id, "internal",
            f"{capability_id} 失败：{type(error).__name__}",
            recovery_hint="换一条相关工具，或报告内部错误；不要根据猜测编造结果。",
            details={"exception_type": type(error).__name__},
        )
    else:
        value = record.output if isinstance(record.output, Mapping) else {"result": record.output}
        result = from_executor_payload(capability_id, value, arguments=arguments)
    if writer is not None:
        warning = _refresh_ground_index(runtime, capability_id)
        if warning:
            result.setdefault("warnings", []).append(warning)
        _rebuild_registry_after_write(runtime, display, capability_id)
    guard.note_result(session.session_id, call_key, result)
    return invoke_ok(result)


def _canvas_drawing_id(display: Any, project_id: str) -> str | None:
    """The drawing the project's canvas last reported, read as ``SessionHub._turn_prompt`` reads it."""

    get_state = getattr(display, "get_state", None)
    if not callable(get_state):
        return None
    try:
        snapshot = get_state(project_id)
    except BridgeError:
        return None
    return drawing_key(snapshot.get("drawing_id")) if isinstance(snapshot, Mapping) else None


def _refresh_ground_index(runtime: Any, capability_id: str) -> str | None:
    """Index what a Ground writer just appended (facts or retractions) before its refs are returned.

    Every fact_ref argument is checked against the index (``_resolve_fact_refs``), so a ref
    is citable in the next call only once indexed. Runs after failed and timed-out calls
    too; a write still running when its call timed out is indexed by the next writer call.
    Takes the index builder's own locks, not ``runtime.ground_lock()``, which a plan intake
    holds for minutes. Without an index refs are not checked, so none is built here.
    A stream exactly as long as the bytes the index covers counts as indexed without
    hashing it again, and a full rebuild is never run here: it outlasts the tool timeout.
    Returns the warning for the result, or None.
    """

    layout = getattr(runtime, "layout", None)
    ground = getattr(layout, "ground", None)
    database = getattr(layout, "ground_index", None)
    if ground is None or database is None or not Path(ground).is_file() or not Path(database).is_file():
        return None
    try:
        if indexed_ground_bytes(database) == Path(ground).stat().st_size:
            return None
        summary = update_ground_index(ground, database, rebuild=False)
    except Exception:
        logger.exception("tools/invoke %s: Ground index refresh failed", capability_id)
        return INDEX_NOT_REFRESHED_WARNING
    if summary.get("mode") == "rebuild_required":
        logger.warning(
            "tools/invoke %s: Ground index %s needs a full rebuild, which is not run inside a tool call; "
            "rebuild it with `python -m cdm_ir.vnext index --project <project root>`",
            capability_id, database,
        )
        return INDEX_REBUILD_REQUIRED_WARNING
    return None


def _rebuild_registry_after_write(runtime: Any, display: Any, capability_id: str) -> None:
    """Rebuild the registry inside the writer's call (30 s or more) once the index refresh changed
    its key, so the next call, often a 5 or 10 s UI tool, finds it built."""

    try:
        _capability_registry(runtime, display)
    except Exception:
        logger.exception("tools/invoke %s: capability registry rebuild after the write failed", capability_id)


def _forbidden_capability(capability_id: str) -> bool:
    lowered = capability_id.casefold()
    if any(segment in FORBIDDEN_INVOKE_SEGMENTS for segment in lowered.split(".")):
        return True
    return any(token in lowered for token in ("bash", "pwsh", "run_code"))


def _trim_fact_refs(value: Any) -> Any:
    """``value`` with every fact-ref string trimmed: the lookup, the closure and the executor see one spelling."""

    if isinstance(value, str):
        text = value.strip()
        return text if text != value and is_fact_ref(text) else value
    if isinstance(value, Mapping):
        return {key: _trim_fact_refs(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_trim_fact_refs(item) for item in value]
    return value


def _resolve_fact_refs(index: Any, arguments: Mapping[str, Any]) -> tuple[tuple[str, ...], list[str]]:
    """Point-lookup closure: allow exactly the argument refs that exist in Ground.

    A prefetched first-N allowlist mis-denies on real projects (a parser pack
    holds >100k facts). Without an index, existence cannot be checked here;
    pass the refs through and let executors report precondition_missing.
    """

    allowed: set[str] = {EMPTY_FACT_REF}
    requested = sorted(extract_fact_refs(arguments))
    if not requested:
        return tuple(sorted(allowed)), []
    if index is None:
        allowed.update(requested)
        return tuple(sorted(allowed)), []
    missing: list[str] = []
    try:
        rows = index.get_many(requested)
    except Exception:
        return tuple(sorted(allowed)), list(requested)
    for ref, row in zip(requested, rows):
        if row is None:
            missing.append(ref)
        else:
            allowed.add(ref)
    return tuple(sorted(allowed)), missing


def _header_token(headers: Mapping[str, str] | None) -> str:
    if headers is None:
        return ""
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return ""
    direct = str(getter(TOOL_INVOKE_TOKEN_HEADER) or getter(TOOL_INVOKE_TOKEN_HEADER.lower()) or "").strip()
    if direct:
        return direct
    authorization = str(getter("Authorization") or getter("authorization") or "").strip()
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def _tokens_match(provided: str, expected: str) -> bool:
    left = provided.encode("utf-8")
    right = expected.encode("utf-8")
    if len(left) != len(right):
        return False
    return secrets.compare_digest(left, right)
