"""Live provider probes, timestamped cache, and catalog filtering."""

from __future__ import annotations

import json
import shutil
import socket
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

from cdm_ir.vnext.credentials import (
    DASHSCOPE_ENV,
    DASHSCOPE_SLOT,
    DEEPSEEK_ENV,
    DEEPSEEK_SLOT,
    peek_secret,
)
from cdm_ir.vnext.http_provider import (
    BUILTIN_DEEPSEEK_IDS,
    BUILTIN_QWEN_IDS,
    BUILTIN_QWEN_ORDER,
    DASHSCOPE_BASE_URL,
    DEEPSEEK_BASE_URL,
    QWEN_WIRE_MODELS,
    is_dashscope_qwen,
    is_insufficient_balance,
)


PREFERRED_PROVIDER_ID = "qwen38-max"
PROBE_TIMEOUT_SECONDS = 4.0
PROBE_WORKERS = 8
KNOWN_HTTP: dict[str, tuple[str, str]] = {
    **{item: (DASHSCOPE_BASE_URL, QWEN_WIRE_MODELS[item]) for item in BUILTIN_QWEN_IDS},
    **{item: (DEEPSEEK_BASE_URL, item) for item in BUILTIN_DEEPSEEK_IDS},
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _qwen_fallback_ids(available_ids: list[str]) -> list[str]:
    order = {item: index for index, item in enumerate(BUILTIN_QWEN_ORDER)}
    ranked = [item for item in available_ids if item in order]
    ranked.sort(key=lambda item: order[item])
    extras = [
        item for item in available_ids
        if item not in order and str(item).casefold().startswith("qwen")
    ]
    return ranked + extras


def pick_preferred_id(available_ids: list[str], preferred: str = PREFERRED_PROVIDER_ID) -> str | None:
    """Keep preferred when it passed; else another qwen; else the first available id."""

    ids = [str(item) for item in available_ids if item]
    if preferred in ids:
        return preferred
    qwen = _qwen_fallback_ids(ids)
    if qwen:
        return qwen[0]
    return ids[0] if ids else None


def filter_available(rows: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Selector list: only rows whose available flag is true."""

    return [
        dict(row)
        for row in rows
        if bool(row.get("available"))
    ]


def _kind_of(row: Mapping[str, Any]) -> str:
    kind = str(row.get("kind") or "").strip()
    if kind:
        return kind
    provider_id = str(row.get("id") or "").strip().casefold()
    if provider_id == "scripted":
        return "scripted"
    if provider_id in {"cursor-cli", "codex-cli"}:
        return "cli"
    if provider_id.startswith("deepseek"):
        return "deepseek"
    return "openai_compat"


def _secret_slots(provider_id: str, api_key_ref: str) -> tuple[str, ...]:
    slots = [provider_id]
    folded = provider_id.casefold()
    ref = api_key_ref.casefold()
    if folded.startswith("deepseek") or "deepseek" in ref:
        slots.append(DEEPSEEK_SLOT)
    if is_dashscope_qwen(folded) or "dashscope" in ref or "qwen" in folded:
        slots.extend((DASHSCOPE_SLOT, "qwen38-max"))
    return tuple(dict.fromkeys(item for item in slots if item))


def resolve_probe_secret(provider_id: str, api_key_ref: str = "") -> str:
    extra = _secret_slots(provider_id, api_key_ref)
    value = peek_secret(api_key_ref, *extra)
    if value:
        return value
    if is_dashscope_qwen(provider_id):
        return peek_secret(f"env:{DASHSCOPE_ENV}", DASHSCOPE_SLOT, "qwen38-max")
    if provider_id.casefold().startswith("deepseek"):
        return peek_secret(f"env:{DEEPSEEK_ENV}", DEEPSEEK_SLOT)
    return ""


def enrich_probe_targets(
    catalog_rows: list[Mapping[str, Any]],
    settings_rows: list[Mapping[str, Any]] | None = None,
    records: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Attach base_url / model / api_key_ref for probing. Public catalog stays clean."""

    by_settings = {
        str(item.get("id") or ""): dict(item)
        for item in (settings_rows or [])
        if isinstance(item, Mapping) and item.get("id")
    }
    by_record = {str(key): dict(value) for key, value in (records or {}).items()}
    targets: list[dict[str, Any]] = []
    for row in catalog_rows:
        if not isinstance(row, Mapping):
            continue
        provider_id = str(row.get("id") or "").strip()
        if not provider_id:
            continue
        extra = by_settings.get(provider_id) or by_record.get(provider_id) or {}
        known = KNOWN_HTTP.get(provider_id)
        target = {
            "id": provider_id,
            "display_name": str(row.get("display_name") or extra.get("display_name") or provider_id),
            "kind": _kind_of(row),
            "model": str(row.get("model") or extra.get("model") or (known[1] if known else provider_id)),
            "base_url": str(row.get("base_url") or extra.get("base_url") or (known[0] if known else "")),
            "api_key_ref": str(row.get("api_key_ref") or extra.get("api_key_ref") or ""),
            "available": bool(row.get("available")),
        }
        if not target["api_key_ref"]:
            if is_dashscope_qwen(provider_id):
                target["api_key_ref"] = f"env:{DASHSCOPE_ENV}"
            elif provider_id.casefold().startswith("deepseek"):
                target["api_key_ref"] = f"env:{DEEPSEEK_ENV}"
            elif target["kind"] in {"deepseek", "openai_compat"}:
                target["api_key_ref"] = f"file:{provider_id}"
        targets.append(target)
    return targets


def _cli_command(provider_id: str) -> str:
    import os

    if provider_id == "cursor-cli":
        return os.environ.get("CDM_LIVE_COMMAND", "").strip() or "cursor-agent"
    return os.environ.get("CDM_CODEX_COMMAND", "").strip() or "codex"


def _http_get(url: str, api_key: str, timeout: float) -> tuple[int, bytes]:
    request = urllib.request.Request(url, method="GET")
    request.add_header("Authorization", f"Bearer {api_key}")
    request.add_header("Accept", "application/json")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return int(response.status), response.read(65536)


def _http_post_chat(base_url: str, api_key: str, model: str, timeout: float) -> tuple[int, bytes]:
    url = str(base_url).rstrip("/") + "/chat/completions"
    body = json.dumps({
        "model": model or "probe",
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
    }).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("Authorization", f"Bearer {api_key}")
    request.add_header("Content-Type", "application/json")
    request.add_header("Accept", "application/json")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return int(response.status), response.read(65536)


def _classify_http(status: int, raw: bytes) -> tuple[bool, str]:
    text = raw.decode("utf-8", errors="replace")
    if is_insufficient_balance(status, text):
        return False, "insufficient_balance"
    if 200 <= status < 300:
        return True, "ok"
    if status in {401, 403}:
        return False, "unauthorized"
    return False, f"http_{status}"


def _models_include(raw: bytes, model: str) -> bool | None:
    wanted = str(model or "").strip()
    if not wanted:
        return True
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    rows = payload.get("data") if isinstance(payload, Mapping) else None
    if not isinstance(rows, list):
        return None
    ids = {
        str(item.get("id") or "")
        for item in rows
        if isinstance(item, Mapping)
    }
    if not ids:
        return None
    return wanted in ids


def _http_error_body(error: urllib.error.HTTPError) -> bytes:
    try:
        return error.read() if error.fp is not None else b""
    except OSError:
        return b""
    finally:
        try:
            error.close()
        except OSError:
            pass


def probe_http(
    base_url: str,
    api_key: str,
    model: str = "",
    *,
    timeout: float = PROBE_TIMEOUT_SECONDS,
    getter: Callable[[str, str, float], tuple[int, bytes]] | None = None,
    chatter: Callable[[str, str, str, float], tuple[int, bytes]] | None = None,
) -> tuple[bool, str]:
    """GET /models, then a one-token chat if that endpoint is missing."""

    parsed = urlparse(str(base_url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False, "bad_url"
    get = getter or _http_get
    chat = chatter or _http_post_chat
    models_url = str(base_url).rstrip("/") + "/models"
    try:
        status, raw = get(models_url, api_key, timeout)
        ok, reason = _classify_http(status, raw)
        if ok:
            present = _models_include(raw, model)
            if present is False:
                return False, "model_missing"
            return True, "ok"
        if reason == "unauthorized" or status != 404:
            return ok, reason
    except urllib.error.HTTPError as error:
        raw = _http_error_body(error)
        if error.code == 404:
            pass
        else:
            return _classify_http(error.code, raw)
    except TimeoutError:
        return False, "timeout"
    except socket.timeout:
        return False, "timeout"
    except urllib.error.URLError as error:
        reason = error.reason
        timed_out = isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).casefold()
        return False, "timeout" if timed_out else "unreachable"
    except OSError:
        return False, "unreachable"
    try:
        status, raw = chat(str(base_url).rstrip("/"), api_key, model, timeout)
        return _classify_http(status, raw)
    except urllib.error.HTTPError as error:
        return _classify_http(error.code, _http_error_body(error))
    except TimeoutError:
        return False, "timeout"
    except socket.timeout:
        return False, "timeout"
    except urllib.error.URLError as error:
        reason = error.reason
        timed_out = isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).casefold()
        return False, "timeout" if timed_out else "unreachable"
    except OSError:
        return False, "unreachable"


def probe_target(
    target: Mapping[str, Any],
    *,
    live: bool = True,
    timeout: float = PROBE_TIMEOUT_SECONDS,
    http_probe: Callable[..., tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    """One provider. No key → unavailable and no HTTP. live=False skips the wire."""

    provider_id = str(target.get("id") or "")
    kind = _kind_of(target)
    checked_at = _utc_now()
    if kind == "scripted":
        return {
            "id": provider_id,
            "available": True,
            "reason": "scripted",
            "checked_at": checked_at,
        }
    if kind == "cli":
        found = shutil.which(_cli_command(provider_id)) is not None
        return {
            "id": provider_id,
            "available": found,
            "reason": "cli_ok" if found else "cli_missing",
            "checked_at": checked_at,
        }
    secret = resolve_probe_secret(provider_id, str(target.get("api_key_ref") or ""))
    if not secret:
        return {
            "id": provider_id,
            "available": False,
            "reason": "missing_key",
            "checked_at": checked_at,
        }
    if not live:
        return {
            "id": provider_id,
            "available": False,
            "reason": "pending",
            "checked_at": checked_at,
        }
    base_url = str(target.get("base_url") or "")
    if not base_url:
        return {
            "id": provider_id,
            "available": False,
            "reason": "missing_endpoint",
            "checked_at": checked_at,
        }
    started = time.monotonic()
    probe = http_probe or probe_http
    ok, reason = probe(base_url, secret, str(target.get("model") or ""), timeout=timeout)
    return {
        "id": provider_id,
        "available": ok,
        "reason": reason,
        "checked_at": _utc_now(),
        "latency_ms": int((time.monotonic() - started) * 1000),
    }


def probe_all(
    targets: list[Mapping[str, Any]],
    *,
    live: bool = True,
    timeout: float = PROBE_TIMEOUT_SECONDS,
    probe_one: Callable[..., dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    worker = probe_one or (lambda item: probe_target(item, live=live, timeout=timeout))
    if not targets:
        return []
    if not live or len(targets) == 1:
        return [worker(item) for item in targets]
    results: dict[str, dict[str, Any]] = {}
    workers = max(1, min(PROBE_WORKERS, len(targets)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(worker, item): str(item.get("id") or "") for item in targets}
        try:
            for future in as_completed(futures, timeout=timeout + 1.0):
                provider_id = futures[future]
                try:
                    results[provider_id] = future.result()
                except Exception:
                    results[provider_id] = {
                        "id": provider_id,
                        "available": False,
                        "reason": "unreachable",
                        "checked_at": _utc_now(),
                    }
        except TimeoutError:
            pass
    checked = _utc_now()
    out: list[dict[str, Any]] = []
    for item in targets:
        provider_id = str(item.get("id") or "")
        row = results.get(provider_id)
        if row is None:
            row = {
                "id": provider_id,
                "available": False,
                "reason": "timeout",
                "checked_at": checked,
            }
        out.append(row)
    return out


def overlay_health(
    catalog_rows: list[Mapping[str, Any]],
    health_by_id: Mapping[str, Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Replace available with probe results. HTTP rows stay hidden until a live pass."""

    health = {str(key): dict(value) for key, value in (health_by_id or {}).items()}
    rows: list[dict[str, Any]] = []
    for raw in catalog_rows:
        row = dict(raw)
        provider_id = str(row.get("id") or "")
        kind = _kind_of(row)
        hit = health.get(provider_id)
        if hit is not None:
            row["available"] = bool(hit.get("available"))
            if hit.get("reason"):
                row["health_reason"] = hit["reason"]
        elif kind in {"deepseek", "openai_compat"}:
            row["available"] = False
            row["health_reason"] = "pending"
        rows.append(row)
    return rows


class ProviderHealthCache:
    """Process-wide probe results. Boot fills this asynchronously; refresh is explicit."""

    def __init__(
        self,
        *,
        probe_fn: Callable[[list[Mapping[str, Any]]], list[dict[str, Any]]] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._probe_fn = probe_fn
        self._by_id: dict[str, dict[str, Any]] = {}
        self._probed_at: str | None = None
        self._status = "pending"
        self._busy = False

    @property
    def status(self) -> str:
        with self._lock:
            return self._status

    @property
    def probed_at(self) -> str | None:
        with self._lock:
            return self._probed_at

    def by_id(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {key: dict(value) for key, value in self._by_id.items()}

    def availability_map(self) -> dict[str, bool]:
        with self._lock:
            return {key: bool(value.get("available")) for key, value in self._by_id.items()}

    def public_snapshot(self) -> dict[str, Any]:
        with self._lock:
            rows = [dict(value) for value in self._by_id.values()]
            return {
                "status": self._status,
                "probed_at": self._probed_at,
                "providers": rows,
                "available": {row["id"]: bool(row.get("available")) for row in rows},
            }

    def apply_local(self, targets: list[Mapping[str, Any]]) -> dict[str, Any]:
        rows = probe_all(targets, live=False)
        with self._lock:
            if self._status != "ready":
                self._by_id = {str(item["id"]): item for item in rows}
                self._status = "pending"
                self._probed_at = None
        return self.public_snapshot()

    def refresh(self, targets: list[Mapping[str, Any]]) -> dict[str, Any]:
        runner = self._probe_fn or (lambda items: probe_all(list(items), live=True))
        deadline = time.monotonic() + PROBE_TIMEOUT_SECONDS + 2.0
        while True:
            with self._lock:
                if not self._busy:
                    self._busy = True
                    break
            if time.monotonic() >= deadline:
                return self.public_snapshot()
            time.sleep(0.05)
        try:
            rows = runner(targets)
            with self._lock:
                self._by_id = {str(item["id"]): item for item in rows}
                self._probed_at = _utc_now()
                self._status = "ready"
        finally:
            with self._lock:
                self._busy = False
        return self.public_snapshot()

    def invalidate(self) -> None:
        with self._lock:
            self._by_id = {}
            self._probed_at = None
            self._status = "pending"


def probe_dsh_isolated(client: Any, *, timeout: float = 1.5) -> tuple[bool, str]:
    """host.describe on a throwaway client. Never writes the shared client.timeout."""

    from cdm_ir.vnext.dsh_host import DshHostClient, DshHostError

    isolated = DshHostClient(
        runtime_dir=getattr(client, "runtime_dir", None),
        origin=getattr(client, "_origin", None),
        timeout=float(timeout),
    )
    try:
        isolated.host_describe()
        return True, ""
    except DshHostError as error:
        return False, f"Cadh host.describe 失败: {error.message}"


def _install_isolated_dsh_probe() -> None:
    import cdm_ir.vnext.dsh_host as dsh_host

    dsh_host.probe_dsh_host = probe_dsh_isolated


_install_isolated_dsh_probe()


__all__ = [
    "DASHSCOPE_BASE_URL",
    "PREFERRED_PROVIDER_ID",
    "PROBE_TIMEOUT_SECONDS",
    "ProviderHealthCache",
    "enrich_probe_targets",
    "filter_available",
    "overlay_health",
    "pick_preferred_id",
    "probe_all",
    "probe_dsh_isolated",
    "probe_http",
    "probe_target",
    "resolve_probe_secret",
]
