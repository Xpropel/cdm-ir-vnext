"""Loopback HTTP client for dsh Host RPC (POST /api/<method>)."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

DSH_HOST_FILENAME = "dsh-host.json"
DEFAULT_DSH_PORT = 13080
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})
DEFAULT_TIMEOUT = 30.0
PROBE_TIMEOUT = 1.5


class DshHostError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = str(code or "internal")
        self.message = str(message)
        self.details = dict(details or {})


def dsh_host_path(runtime_dir: Path) -> Path:
    return Path(runtime_dir).expanduser() / DSH_HOST_FILENAME


def load_dsh_host_record(runtime_dir: Path) -> dict[str, Any] | None:
    path = dsh_host_path(runtime_dir)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, Mapping):
        return None
    return dict(payload)


def write_dsh_host_record(
    runtime_dir: Path,
    *,
    host: str = "127.0.0.1",
    port: int = DEFAULT_DSH_PORT,
    pid: int | None = None,
) -> Path:
    origin = f"http://{host}:{int(port)}"
    payload: dict[str, Any] = {
        "host": host,
        "port": int(port),
        "origin": origin,
    }
    if pid is not None:
        payload["pid"] = int(pid)
    path = dsh_host_path(runtime_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def origin_from_record(record: Mapping[str, Any] | None) -> str:
    if not record:
        return f"http://127.0.0.1:{DEFAULT_DSH_PORT}"
    origin = str(record.get("origin") or "").strip().rstrip("/")
    if origin:
        return origin
    port = int(record.get("port") or DEFAULT_DSH_PORT)
    host = str(record.get("host") or "127.0.0.1").strip() or "127.0.0.1"
    return f"http://{host}:{port}"


class DshHostClient:
    """POST /api/session.prompt (and the rest of rpc-map) on loopback only."""

    def __init__(
        self,
        *,
        runtime_dir: Path | None = None,
        origin: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.runtime_dir = Path(runtime_dir).expanduser() if runtime_dir else None
        self._origin = str(origin).rstrip("/") if origin else None
        self.timeout = float(timeout)

    def origin(self) -> str:
        if self._origin:
            origin = self._origin
        else:
            if self.runtime_dir is None:
                raise DshHostError("internal", "Cadh 侧车 origin 未配置")
            record = load_dsh_host_record(self.runtime_dir)
            if record is None:
                raise DshHostError("internal", f"missing {dsh_host_path(self.runtime_dir)}")
            origin = origin_from_record(record)
        _assert_loopback(origin)
        return origin

    def call(
        self,
        method: str,
        payload: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> Any:
        rpc_id = str(uuid.uuid4())
        message = {
            "type": "client-request",
            "rpcId": rpc_id,
            "method": method,
            "payload": dict(payload or {}),
        }
        url = f"{self.origin()}/api/{method}"
        raw = json.dumps(message, ensure_ascii=False).encode("utf-8")
        request = Request(
            url,
            data=raw,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=self.timeout if timeout is None else float(timeout)) as response:
                body = response.read()
        except HTTPError as error:
            raise DshHostError("internal", f"Cadh {method} HTTP {error.code}") from error
        except URLError as error:
            raise DshHostError("internal", f"Cadh {method} 传输失败: {error.reason}") from error
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise DshHostError("internal", f"Cadh {method} 返回了无效 JSON") from error
        if not isinstance(parsed, Mapping):
            raise DshHostError("internal", f"Cadh {method} 返回了非对象")
        if parsed.get("rpcId") not in (None, rpc_id) and parsed.get("rpcId") != rpc_id:
            raise DshHostError("internal", f"rpcId mismatch for {method}")
        result = parsed.get("result")
        if not isinstance(result, Mapping):
            raise DshHostError("internal", f"Cadh {method} 缺少 result")
        if result.get("ok") is True:
            return result.get("value")
        error = result.get("error") if isinstance(result.get("error"), Mapping) else {}
        raise DshHostError(
            str(error.get("code") or "internal"),
            str(error.get("message") or f"Cadh {method} 失败"),
            details=error.get("details") if isinstance(error.get("details"), Mapping) else {},
        )

    def session_create(
        self,
        *,
        session_id: str | None = None,
        cwd: str | None = None,
        agent_preset: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if session_id:
            payload["sessionId"] = session_id
        if cwd:
            payload["cwd"] = cwd
        if agent_preset:
            payload["agentPreset"] = agent_preset
        return _object(self.call("session.create", payload), "session.create")

    def session_prompt(self, session_id: str, text: str, *, mode: str = "queue") -> dict[str, Any]:
        return _object(self.call("session.prompt", {
            "sessionId": session_id,
            "mode": mode,
            "content": [{"type": "text", "text": text}],
        }), "session.prompt")

    def session_history(
        self,
        session_id: str,
        *,
        before_seq: int | None = None,
        max_messages: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"sessionId": session_id}
        if before_seq is not None:
            payload["beforeSeq"] = before_seq
        if max_messages is not None:
            payload["maxMessages"] = max_messages
        return _object(self.call("session.history", payload), "session.history")

    def session_cancel(self, session_id: str) -> dict[str, Any]:
        return _object(self.call("session.cancel", {"sessionId": session_id}), "session.cancel")

    def workspace_archive_session(self, session_id: str) -> dict[str, Any]:
        return _object(
            self.call("workspace.archiveSession", {"sessionId": session_id}),
            "workspace.archiveSession",
        )

    def session_select_model(
        self,
        session_id: str,
        provider: str,
        model: str,
        *,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "sessionId": session_id,
            "provider": provider,
            "model": model,
        }
        if reasoning_effort:
            payload["reasoningEffort"] = reasoning_effort
        return _object(self.call("session.selectModel", payload), "session.selectModel")

    def llm_models(self) -> dict[str, Any]:
        return _object(self.call("llm.models", {}), "llm.models")

    def llm_providers(self) -> dict[str, Any]:
        return _object(self.call("llm.providers", {}), "llm.providers")

    def settings_mutate(
        self,
        ns: str,
        ops: list[Mapping[str, Any]],
        *,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"ns": ns, "ops": [dict(item) for item in ops]}
        if expected_revision is not None:
            payload["expectedRevision"] = int(expected_revision)
        return _object(self.call("settings.mutate", payload), "settings.mutate")

    def settings_describe(self) -> dict[str, Any]:
        return _object(self.call("settings.describe", {}), "settings.describe")

    def credentials_set(self, ref: str, value: str) -> dict[str, Any]:
        return _object(self.call("credentials.set", {"ref": ref, "value": value}), "credentials.set")

    def host_describe(self, *, timeout: float | None = None) -> dict[str, Any]:
        return _object(self.call("host.describe", {}, timeout=timeout), "host.describe")


def probe_dsh_host(client: DshHostClient, *, timeout: float = PROBE_TIMEOUT) -> tuple[bool, str]:
    """SessionHub boot probe: dsh-host.json + host.describe. Short timeout."""

    try:
        client.host_describe(timeout=timeout)
        return True, ""
    except DshHostError as error:
        return False, f"Cadh host.describe 失败: {error.message}"


def _assert_loopback(origin: str) -> None:
    parsed = urlparse(origin)
    host = (parsed.hostname or "").strip()
    if host not in LOOPBACK_HOSTS:
        raise DshHostError("internal", f"Cadh 侧车不是 loopback（{host}）")
    if parsed.scheme not in {"http", "https"}:
        raise DshHostError("internal", f"Cadh 侧车 scheme 不是 http（{parsed.scheme}）")


def _object(value: Any, method: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise DshHostError("internal", f"Cadh {method} 返回值不是对象")
    return dict(value)
