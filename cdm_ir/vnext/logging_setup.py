"""Structured logging for the vnext desktop bridge stack.

Files live under <runtime_dir>/logs/:
- bridge-app.log      application log (rotating, human readable, mirrored to console)
- bridge-access.jsonl HTTP access log (rotating JSON lines: ts/method/path/status/duration/request_id)
- client.jsonl        renderer error reports ingested via POST /api/v1/logs/client (rate limited)
- debug.jsonl         TRACE/DEBUG instrumentation (phase 3); empty unless a
  component switch is on (CADH_LOG_LEVEL_<COMPONENT> or POST /api/v1/dev/loglevel)

dev.sh writes {bridge,dsh,vite,electron}.out.log, launcher.log and
monitor.jsonl (periodic liveness samples + exit summaries from
desktop/scripts/monitor.mjs) into the same directory. query_logs() serves all
of them to GET /api/v1/dev/logs with level/time/request_id/keyword filters;
compute_metrics() aggregates the access log for GET /api/v1/dev/metrics.
Both are gated by CADH_DEV_API, same switch as the dev test endpoints.

Level comes from CADH_LOG_LEVEL (default INFO); TRACE (custom level 5) is
recognized. Per-component debug switches (tools/selection/session/import/dsh
plus "bridge" for the app logger) come from CADH_LOG_LEVEL_<COMPONENT> at boot
or POST /api/v1/dev/loglevel at runtime (optional ttl auto-revert). ERROR and
WARN always reach bridge-app.log: the "bridge" switch is clamped at WARNING.
Rotation is size based (10MB x 5; debug.jsonl 5MB x 5). Access lines use
lightweight json.dumps formatting so hot paths (hit-index, media, events
polling) stay cheap.
"""

from __future__ import annotations

import contextvars
import json
import logging
import math
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.vnext.desktop_bridge.errors import BridgeError

APP_LOGGER_NAME = "cdm_ir.vnext"
ACCESS_LOGGER_NAME = "cdm_ir.vnext.access"

LOG_MAX_BYTES = 10 * 1024 * 1024
LOG_BACKUP_COUNT = 5

APP_LOG_FILENAME = "bridge-app.log"
ACCESS_LOG_FILENAME = "bridge-access.jsonl"
CLIENT_LOG_FILENAME = "client.jsonl"

# GET /api/v1/dev/logs?component=... — closed allowlist, never touch user paths.
COMPONENT_FILES: dict[str, str] = {
    "bridge": "bridge.out.log",
    "dsh": "dsh.out.log",
    "vite": "vite.out.log",
    "electron": "electron.out.log",
    "client": CLIENT_LOG_FILENAME,
    "launcher": "launcher.log",
    "bridge-app": APP_LOG_FILENAME,
    "bridge-access": ACCESS_LOG_FILENAME,
    "monitor": "monitor.jsonl",
    # CH-3 test-API smoke reports land here per the CH-3/CH-4 format agreement.
    "backend-smoke": "backend-smoke.jsonl",
    # TRACE/DEBUG instrumentation (phase 3), empty unless a debug switch is on.
    "debug": "debug.jsonl",
}

TAIL_DEFAULT = 200
TAIL_MAX = 2000
# When filters are active we scan further back than the returned tail so a
# sparse match (e.g. one request_id) is still found without reading whole files.
FILTER_SCAN_MAX = 5000

_SENSITIVE_QUERY_KEYS = ("token", "key", "secret", "auth", "password", "credential")

_lock = threading.Lock()
_state: dict[str, Any] = {"logs_dir": None}

# Request correlation: the HTTP handler stashes the active request id here so
# every app-log line written while serving that request carries the same id
# that shows up in bridge-access.jsonl and in the response envelope.
_request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "cdm_ir_request_id", default="",
)


def set_current_request_id(request_id: str) -> None:
    _request_id_var.set(request_id or "")


def get_current_request_id() -> str:
    return _request_id_var.get()


class _RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = _request_id_var.get() or "-"
        return True


def logs_dir(runtime_dir: Path) -> Path:
    path = Path(runtime_dir).expanduser() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def resolve_log_level(raw: str | None = None) -> int:
    text = (raw if raw is not None else os.environ.get("CADH_LOG_LEVEL", "")).strip().upper()
    if text == "TRACE":
        return TRACE_LEVEL
    if text in {"DEBUG", "INFO", "WARNING", "WARN", "ERROR", "CRITICAL"}:
        return logging.getLevelName("WARNING" if text == "WARN" else text)
    return logging.INFO


def dev_api_enabled() -> bool:
    """Same gate as the CADH_DEV_API test endpoints (see desktop_bridge/dev_api)."""

    return os.environ.get("CADH_DEV_API", "").strip().casefold() in {"1", "true", "yes", "on"}


def _rotating_handler(
    path: Path, formatter: logging.Formatter, *, max_bytes: int = LOG_MAX_BYTES
) -> RotatingFileHandler:
    handler = RotatingFileHandler(
        path,
        maxBytes=max_bytes,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
        delay=True,
    )
    handler.setFormatter(formatter)
    return handler


def _close_handlers(logger: logging.Logger) -> None:
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass


def init_logging(runtime_dir: Path, *, level: int | None = None) -> logging.Logger:
    """Idempotent for the same runtime dir; re-targets files when the dir changes."""

    resolved = logs_dir(runtime_dir)
    chosen = resolve_log_level() if level is None else level
    with _lock:
        app = logging.getLogger(APP_LOGGER_NAME)
        access = logging.getLogger(ACCESS_LOGGER_NAME)
        debug = logging.getLogger(DEBUG_LOGGER_NAME)
        fresh_dir = _state["logs_dir"] != resolved
        if fresh_dir:
            _close_handlers(app)
            _close_handlers(access)
            _close_handlers(debug)
            app_formatter = logging.Formatter(
                "%(asctime)s %(levelname)s %(name)s [%(request_id)s]: %(message)s",
            )
            request_id_filter = _RequestIdFilter()
            file_handler = _rotating_handler(resolved / APP_LOG_FILENAME, app_formatter)
            file_handler.addFilter(request_id_filter)
            app.addHandler(file_handler)
            console = logging.StreamHandler()
            console.setFormatter(app_formatter)
            console.addFilter(request_id_filter)
            app.addHandler(console)
            app.propagate = False
            access.addHandler(
                _rotating_handler(resolved / ACCESS_LOG_FILENAME, logging.Formatter("%(message)s")),
            )
            access.propagate = False
            # TRACE/DEBUG instrumentation: separate file so debugging sessions
            # cannot balloon bridge-app.log; empty unless a switch is on.
            debug.addHandler(
                _rotating_handler(
                    resolved / DEBUG_LOG_FILENAME,
                    logging.Formatter("%(message)s"),
                    max_bytes=DEBUG_LOG_MAX_BYTES,
                ),
            )
            debug.propagate = False
            _state["logs_dir"] = resolved
        app.setLevel(chosen)
        access.setLevel(logging.INFO)
        # INFO on the debug root suppresses TRACE/DEBUG records from any
        # component whose level was not explicitly raised.
        if debug.level == logging.NOTSET:
            debug.setLevel(logging.INFO)
    if fresh_dir:
        _apply_env_component_levels()
    return app


def get_app_logger(name: str | None = None) -> logging.Logger:
    if not name:
        return logging.getLogger(APP_LOGGER_NAME)
    if name.startswith(f"{APP_LOGGER_NAME}."):
        return logging.getLogger(name)
    return logging.getLogger(f"{APP_LOGGER_NAME}.{name}")


def get_access_logger() -> logging.Logger:
    return logging.getLogger(ACCESS_LOGGER_NAME)


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


def sanitize_path(raw_path: str) -> str:
    """Redact token-ish query values; keep the rest verbatim for grep-ability."""

    path, sep, query = raw_path.partition("?")
    if not sep or not query:
        return raw_path
    pieces: list[str] = []
    for pair in query.split("&"):
        name, eq, _value = pair.partition("=")
        folded = name.casefold()
        if eq and any(mark in folded for mark in _SENSITIVE_QUERY_KEYS):
            pieces.append(f"{name}=***")
        else:
            pieces.append(pair)
    return f"{path}?{'&'.join(pieces)}"


def format_access_line(
    *,
    method: str,
    path: str,
    status: int,
    duration_ms: float | None,
    request_id: str,
    client: str = "",
) -> str:
    record: dict[str, Any] = {
        "ts": _now_iso(),
        "method": method,
        "path": sanitize_path(path),
        "status": status,
        "duration_ms": round(duration_ms, 2) if duration_ms is not None else None,
        "request_id": request_id,
    }
    if client:
        record["client"] = client
    return json.dumps(record, ensure_ascii=False, separators=(",", ":"))


def log_access(
    *,
    method: str,
    path: str,
    status: int,
    duration_ms: float | None,
    request_id: str,
    client: str = "",
) -> None:
    get_access_logger().info(
        format_access_line(
            method=method,
            path=path,
            status=status,
            duration_ms=duration_ms,
            request_id=request_id,
            client=client,
        ),
    )


# --- debug plane (phase 3): TRACE level, per-component switches, debug.jsonl

TRACE_LEVEL = 5
logging.addLevelName(TRACE_LEVEL, "TRACE")

DEBUG_LOGGER_NAME = f"{APP_LOGGER_NAME}.debug"
DEBUG_LOG_FILENAME = "debug.jsonl"
DEBUG_LOG_MAX_BYTES = 5 * 1024 * 1024
DEBUG_MAX_LINE_CHARS = 16_000

# Named instrumentation streams (all write debug.jsonl). "bridge" is the app
# logger itself (bridge-app.log verbosity) and is controlled through the same
# switch surface for a single mental model.
TRACE_COMPONENTS = ("tools", "selection", "session", "import", "dsh")
LEVEL_COMPONENTS = ("bridge", *TRACE_COMPONENTS)

_LEVEL_NAMES = {
    "TRACE": TRACE_LEVEL,
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARN": logging.WARNING,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}

_level_lock = threading.Lock()
# component -> {"level": int, "revert_at": datetime|None, "timer": Timer|None}
_level_overrides: dict[str, dict[str, Any]] = {}


def parse_level_name(text: str) -> int:
    name = str(text or "").strip().upper()
    value = _LEVEL_NAMES.get(name)
    if value is None:
        known = "|".join(sorted(_LEVEL_NAMES))
        raise BridgeError("bad_request", f"level must be one of: {known}")
    return value


def _trace_logger(component: str) -> logging.Logger:
    return logging.getLogger(f"{DEBUG_LOGGER_NAME}.{component}")


def trace_enabled(component: str) -> bool:
    """The short-circuit for instrumentation call sites: cheap when off."""

    return _trace_logger(component).isEnabledFor(TRACE_LEVEL)


def summarize_payload(value: Any, *, max_chars: int = 400, _depth: int = 0) -> Any:
    """Bounded, redacted view of arbitrary payloads for debug.jsonl.

    Sensitive key names are masked (same markers as access-log redaction),
    strings are truncated, and depth/width are capped so a single trace line
    can never balloon the file.
    """

    if _depth >= 4:
        return "…"
    if isinstance(value, Mapping):
        summary: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 20:
                summary["…"] = f"+{len(value) - 20} keys"
                break
            name = str(key)
            if any(marker in name.casefold() for marker in _SENSITIVE_QUERY_KEYS):
                summary[name] = "***"
            else:
                summary[name] = summarize_payload(item, max_chars=max_chars, _depth=_depth + 1)
        return summary
    if isinstance(value, (list, tuple)):
        items = [
            summarize_payload(item, max_chars=max_chars, _depth=_depth + 1)
            for item in list(value)[:10]
        ]
        if len(value) > 10:
            items.append(f"…+{len(value) - 10} items")
        return items
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    text = value if isinstance(value, str) else str(value)
    if len(text) > max_chars:
        return text[:max_chars] + f"…(+{len(text) - max_chars} chars)"
    return text


def emit_trace(component: str, event: str, **fields: Any) -> None:
    """One structured TRACE line into debug.jsonl; no-op unless switched on.

    Callers building expensive summaries should guard with trace_enabled()
    first; this function re-checks so a bare call is still safe.
    """

    logger = _trace_logger(component)
    if not logger.isEnabledFor(TRACE_LEVEL):
        return
    record: dict[str, Any] = {
        "ts": _now_iso(),
        "level": "TRACE",
        "component": component,
        "event": str(event),
    }
    request_id = get_current_request_id()
    if request_id:
        record["request_id"] = request_id
    # Route the whole field dict through the summarizer so sensitive top-level
    # field names ("token", "api_key", ...) are redacted like nested ones.
    record.update(summarize_payload(dict(fields)))
    text = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(text) > DEBUG_MAX_LINE_CHARS:
        text = json.dumps(
            {
                "ts": record["ts"],
                "level": "TRACE",
                "component": component,
                "event": record["event"],
                "truncated": True,
                "head": text[: DEBUG_MAX_LINE_CHARS - 200],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
    logger.log(TRACE_LEVEL, text)


def _apply_component_level(component: str, value: int) -> None:
    if component == "bridge":
        logging.getLogger(APP_LOGGER_NAME).setLevel(value)
    else:
        _trace_logger(component).setLevel(value)


def _default_component_level(component: str) -> int:
    return resolve_log_level() if component == "bridge" else logging.NOTSET


def _revert_component_level(component: str) -> None:
    with _level_lock:
        entry = _level_overrides.pop(component, None)
        if entry is None:
            return
        timer = entry.get("timer")
        if timer is not None:
            timer.cancel()
        _apply_component_level(component, _default_component_level(component))
    get_app_logger().info("log level for %s reverted to default", component)


def set_component_level(
    component: str, level: str, *, ttl_minutes: float | None = None
) -> dict[str, Any]:
    """Runtime debug switch; optional ttl auto-reverts so nobody forgets it on.

    "bridge" is clamped to WARNING at most: ERROR/WARN must always reach
    bridge-app.log, the debug surface can only add verbosity, never mute
    failures.
    """

    name = str(component or "").strip().casefold()
    if name not in LEVEL_COMPONENTS:
        known = "|".join(LEVEL_COMPONENTS)
        raise BridgeError("bad_request", f"component must be one of: {known}")
    value = parse_level_name(level)
    if name == "bridge":
        value = min(value, logging.WARNING)
    revert_at: datetime | None = None
    timer: threading.Timer | None = None
    if ttl_minutes is not None:
        try:
            ttl = float(ttl_minutes)
        except (TypeError, ValueError) as error:
            raise BridgeError("bad_request", "ttl_minutes must be a number") from error
        if not math.isfinite(ttl) or ttl <= 0 or ttl > 24 * 60:
            raise BridgeError("bad_request", "ttl_minutes must be in (0, 1440]")
        revert_at = datetime.now(timezone.utc).astimezone() + timedelta(minutes=ttl)
        timer = threading.Timer(ttl * 60.0, _revert_component_level, args=(name,))
        timer.daemon = True
    with _level_lock:
        previous = _level_overrides.pop(name, None)
        if previous is not None and previous.get("timer") is not None:
            previous["timer"].cancel()
        _apply_component_level(name, value)
        _level_overrides[name] = {"level": value, "revert_at": revert_at, "timer": timer}
    if timer is not None:
        timer.start()
    get_app_logger().info(
        "log level for %s set to %s%s",
        name,
        logging.getLevelName(value),
        f" (auto-revert in {ttl_minutes}min)" if revert_at else "",
    )
    return _component_state(name)


def reset_component_levels() -> dict[str, Any]:
    with _level_lock:
        names = list(_level_overrides)
        for name in names:
            entry = _level_overrides.pop(name)
            timer = entry.get("timer")
            if timer is not None:
                timer.cancel()
            _apply_component_level(name, _default_component_level(name))
    if names:
        get_app_logger().info("log levels reset to defaults: %s", ", ".join(names))
    return logging_state()


def _component_state(component: str) -> dict[str, Any]:
    if component == "bridge":
        effective = logging.getLogger(APP_LOGGER_NAME).getEffectiveLevel()
    else:
        effective = _trace_logger(component).getEffectiveLevel()
    with _level_lock:
        entry = _level_overrides.get(component)
        revert_at = entry.get("revert_at") if entry else None
    state: dict[str, Any] = {
        "component": component,
        "level": logging.getLevelName(effective),
        "override": entry is not None,
        "revert_at": revert_at.isoformat() if revert_at else None,
    }
    if component != "bridge":
        state["trace_enabled"] = effective <= TRACE_LEVEL
    return state


def logging_state() -> dict[str, Any]:
    """Current effective levels, for /dev/metrics and the loglevel endpoint."""

    return {
        "default": logging.getLevelName(resolve_log_level()),
        "components": [_component_state(name) for name in LEVEL_COMPONENTS],
    }


def _apply_env_component_levels() -> None:
    for component in LEVEL_COMPONENTS:
        raw = os.environ.get(f"CADH_LOG_LEVEL_{component.upper()}", "").strip()
        if not raw:
            continue
        try:
            set_component_level(component, raw)
        except BridgeError:
            get_app_logger().warning(
                "ignoring invalid CADH_LOG_LEVEL_%s=%r", component.upper(), raw,
            )


class ClientLogSink:
    """Ingests renderer error batches into client.jsonl with a sliding-window rate limit."""

    MAX_BATCH = 50
    MAX_ENTRY_CHARS = 16_000

    def __init__(
        self,
        runtime_dir: Path,
        *,
        max_per_minute: int = 120,
        window_seconds: float = 60.0,
    ) -> None:
        self.path = logs_dir(runtime_dir) / CLIENT_LOG_FILENAME
        self.max_per_minute = max(1, int(max_per_minute))
        self.window_seconds = float(window_seconds)
        self._timestamps: list[float] = []
        self._lock = threading.Lock()
        self._handler = RotatingFileHandler(
            self.path,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
            delay=True,
        )
        self._handler.setFormatter(logging.Formatter("%(message)s"))

    def close(self) -> None:
        try:
            self._handler.close()
        except Exception:
            pass

    def _budget(self, count: int) -> int:
        now = time.monotonic()
        floor = now - self.window_seconds
        with self._lock:
            self._timestamps = [item for item in self._timestamps if item >= floor]
            allowed = min(count, self.max_per_minute - len(self._timestamps))
            if allowed > 0:
                self._timestamps.extend([now] * allowed)
        return max(0, allowed)

    def _write_line(self, payload: Mapping[str, Any]) -> None:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(text) > self.MAX_ENTRY_CHARS:
            text = json.dumps(
                {
                    "received_at": payload.get("received_at"),
                    "truncated": True,
                    "head": text[: self.MAX_ENTRY_CHARS],
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
        record = logging.LogRecord(
            name="cdm_ir.vnext.client",
            level=logging.INFO,
            pathname=__file__,
            lineno=0,
            msg=text,
            args=(),
            exc_info=None,
        )
        self._handler.emit(record)

    def accept(self, body: Any, *, client_host: str | None = None) -> dict[str, Any]:
        if not isinstance(body, Mapping):
            raise BridgeError("bad_request", "JSON object body required")
        raw_entries = body.get("entries")
        if not isinstance(raw_entries, list):
            raise BridgeError("bad_request", "entries must be a list")
        entries = [item for item in raw_entries if isinstance(item, Mapping)]
        entries = entries[: self.MAX_BATCH]
        allowed = self._budget(len(entries))
        received_at = _now_iso()
        for entry in entries[:allowed]:
            payload = dict(entry)
            payload["received_at"] = received_at
            if client_host:
                payload["client_host"] = client_host
            self._write_line(payload)
        dropped = len(raw_entries) - allowed
        return {
            "accepted": allowed,
            "dropped": max(0, dropped),
            "rate_limited": allowed < len(entries),
        }


def _tail_lines(path: Path, count: int) -> list[str]:
    block = 8192
    chunks: list[bytes] = []
    newlines = 0
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        position = handle.tell()
        while position > 0 and newlines <= count:
            step = min(block, position)
            position -= step
            handle.seek(position)
            chunk = handle.read(step)
            chunks.append(chunk)
            newlines += chunk.count(b"\n")
    text = b"".join(reversed(chunks)).decode("utf-8", "replace")
    lines = text.splitlines()
    return lines[-count:]


def tail_log(runtime_dir: Path, component: str, tail: int = TAIL_DEFAULT) -> dict[str, Any]:
    name = str(component or "").strip().casefold()
    filename = COMPONENT_FILES.get(name)
    if filename is None:
        known = "|".join(sorted(COMPONENT_FILES))
        raise BridgeError("bad_request", f"component must be one of: {known}")
    count = max(1, min(int(tail), TAIL_MAX))
    path = logs_dir(Path(runtime_dir)) / filename
    if not path.is_file():
        return {
            "component": name,
            "file": str(path),
            "exists": False,
            "size_bytes": 0,
            "tail": count,
            "lines": [],
        }
    return {
        "component": name,
        "file": str(path),
        "exists": True,
        "size_bytes": path.stat().st_size,
        "tail": count,
        "lines": _tail_lines(path, count),
    }


# --- filtered log queries -------------------------------------------------

# Matches both logging's asctime ("2026-08-26 23:03:27,123") and ISO 8601
# prefixes ("2026-08-26T23:03:27.696Z" / "+08:00") at the start of a line.
_LINE_TS_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:[.,](\d{1,6}))?"
    r"(Z|[+-]\d{2}:?\d{2})?",
)

_LEVEL_TOKENS = ("CRITICAL", "ERROR", "WARNING", "WARN", "INFO", "DEBUG")


def parse_when(text: str) -> datetime:
    """Parse a since/until query value; naive stamps are taken as local time."""

    cleaned = str(text or "").strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError as error:
        raise BridgeError("bad_request", f"invalid timestamp: {text!r}") from error
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def _try_iso(raw: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def _json_record(line: str) -> dict[str, Any] | None:
    text = line.strip()
    if not text.startswith("{"):
        return None
    try:
        record = json.loads(text)
    except json.JSONDecodeError:
        return None
    return record if isinstance(record, dict) else None


def _line_timestamp(line: str, record: dict[str, Any] | None) -> datetime | None:
    if record is not None:
        # started_at covers CH-3's backend-smoke run records.
        for key in ("ts", "received_at", "time", "started_at"):
            raw = record.get(key)
            if isinstance(raw, str):
                parsed = _try_iso(raw)
                if parsed is not None:
                    return parsed
        return None
    match = _LINE_TS_RE.match(line.strip())
    if not match:
        return None
    date_part, time_part, fraction, offset = match.groups()
    text = f"{date_part}T{time_part}"
    if fraction:
        text += f".{fraction[:6]}"
    if offset:
        text += "+00:00" if offset == "Z" else offset
    return _try_iso(text)


def _line_level(line: str, record: dict[str, Any] | None) -> str:
    if record is not None:
        for key in ("level", "kind"):
            raw = record.get(key)
            if isinstance(raw, str) and raw:
                return raw
        return ""
    for token in _LEVEL_TOKENS:
        if token in line:
            return token
    return ""


def query_logs(
    runtime_dir: Path,
    component: str,
    *,
    tail: int = TAIL_DEFAULT,
    level: str | None = None,
    since: str | None = None,
    until: str | None = None,
    request_id: str | None = None,
    contains: str | None = None,
) -> dict[str, Any]:
    """tail_log plus filters; scans up to FILTER_SCAN_MAX lines from the end.

    - level: case-insensitive substring of the structured "level"/"kind" field
      (JSONL) or the log-level token (text logs); raw lines without a level
      fall back to a whole-line substring match.
    - since/until: ISO 8601; lines without a parseable timestamp are dropped
      whenever a time filter is active.
    - request_id / contains: substring matches on the raw line.
    """

    name = str(component or "").strip().casefold()
    filename = COMPONENT_FILES.get(name)
    if filename is None:
        known = "|".join(sorted(COMPONENT_FILES))
        raise BridgeError("bad_request", f"component must be one of: {known}")
    count = max(1, min(int(tail), TAIL_MAX))
    since_dt = parse_when(since) if since else None
    until_dt = parse_when(until) if until else None
    level_needle = (level or "").strip().casefold()
    rid_needle = (request_id or "").strip()
    contains_needle = (contains or "").strip().casefold()
    filters_active = bool(level_needle or since_dt or until_dt or rid_needle or contains_needle)

    filters_echo: dict[str, Any] = {
        "level": level_needle or None,
        "since": since_dt.isoformat() if since_dt else None,
        "until": until_dt.isoformat() if until_dt else None,
        "request_id": rid_needle or None,
        "contains": contains_needle or None,
    }
    path = logs_dir(Path(runtime_dir)) / filename
    if not path.is_file():
        return {
            "component": name,
            "file": str(path),
            "exists": False,
            "size_bytes": 0,
            "tail": count,
            "filters": filters_echo,
            "scanned": 0,
            "matched": 0,
            "lines": [],
        }

    scan = max(count, FILTER_SCAN_MAX) if filters_active else count
    candidates = _tail_lines(path, scan)
    if not filters_active:
        matched = candidates
    else:
        matched = []
        for line in candidates:
            if rid_needle and rid_needle not in line:
                continue
            if contains_needle and contains_needle not in line.casefold():
                continue
            record = _json_record(line) if (level_needle or since_dt or until_dt) else None
            if level_needle:
                found = _line_level(line, record)
                haystack = found.casefold() if found else line.casefold()
                if level_needle not in haystack:
                    continue
            if since_dt or until_dt:
                stamp = _line_timestamp(line, record)
                if stamp is None:
                    continue
                if since_dt and stamp < since_dt:
                    continue
                if until_dt and stamp > until_dt:
                    continue
            matched.append(line)
    return {
        "component": name,
        "file": str(path),
        "exists": True,
        "size_bytes": path.stat().st_size,
        "tail": count,
        "filters": filters_echo,
        "scanned": len(candidates),
        "matched": len(matched),
        "lines": matched[-count:],
    }


# --- metrics from the access log ------------------------------------------

METRICS_SCAN_MAX = 50_000
METRICS_ROUTE_CAP = 40
_ID_COLLECTIONS = {"sessions", "projects"}

KEY_ROUTES = {
    "session_create": "POST /api/v1/sessions",
    "session_message": "POST /api/v1/sessions/:id/messages",
    "tool_invoke": "POST /api/v1/tools/invoke",
}


def normalize_route(method: str, path: str) -> str:
    """Group access-log paths: collection ids become :id, media collapses."""

    clean = path.partition("?")[0]
    parts = [item for item in clean.split("/") if item]
    out: list[str] = []
    previous = ""
    for part in parts:
        if previous == "media":
            out.append("*")
            break
        out.append(":id" if previous in _ID_COLLECTIONS else part)
        previous = part
    return f"{method} /{'/'.join(out)}"


def _percentile(sorted_values: list[float], q: float) -> float | None:
    if not sorted_values:
        return None
    index = min(len(sorted_values) - 1, max(0, math.ceil(q / 100 * len(sorted_values)) - 1))
    return round(sorted_values[index], 2)


def _duration_stats(durations: list[float]) -> dict[str, Any]:
    ordered = sorted(durations)
    if not ordered:
        return {"p50": None, "p90": None, "p99": None, "avg": None, "max": None}
    return {
        "p50": _percentile(ordered, 50),
        "p90": _percentile(ordered, 90),
        "p99": _percentile(ordered, 99),
        "avg": round(sum(ordered) / len(ordered), 2),
        "max": round(ordered[-1], 2),
    }


def _route_bucket() -> dict[str, Any]:
    return {"count": 0, "errors_4xx": 0, "errors_5xx": 0, "durations": []}


def compute_metrics(runtime_dir: Path, *, window_minutes: int = 60) -> dict[str, Any]:
    """Rolling aggregate over the access-log tail; dev-gated, never on hot paths."""

    window = max(1, min(int(window_minutes), 24 * 60))
    now = datetime.now(timezone.utc).astimezone()
    floor = now - timedelta(minutes=window)
    directory = logs_dir(Path(runtime_dir))
    access_path = directory / ACCESS_LOG_FILENAME

    scanned = 0
    in_window = 0
    total_4xx = 0
    total_5xx = 0
    all_durations: list[float] = []
    routes: dict[str, dict[str, Any]] = {}
    if access_path.is_file():
        for line in _tail_lines(access_path, METRICS_SCAN_MAX):
            record = _json_record(line)
            if record is None:
                continue
            scanned += 1
            stamp = _try_iso(str(record.get("ts") or ""))
            if stamp is None or stamp < floor:
                continue
            in_window += 1
            status = int(record.get("status") or 0)
            if 400 <= status < 500:
                total_4xx += 1
            elif status >= 500:
                total_5xx += 1
            route = normalize_route(
                str(record.get("method") or ""), str(record.get("path") or ""),
            )
            bucket = routes.setdefault(route, _route_bucket())
            bucket["count"] += 1
            if 400 <= status < 500:
                bucket["errors_4xx"] += 1
            elif status >= 500:
                bucket["errors_5xx"] += 1
            duration = record.get("duration_ms")
            if isinstance(duration, (int, float)):
                bucket["durations"].append(float(duration))
                all_durations.append(float(duration))

    route_rows = [
        {
            "route": route,
            "count": bucket["count"],
            "errors_4xx": bucket["errors_4xx"],
            "errors_5xx": bucket["errors_5xx"],
            "latency_ms": _duration_stats(bucket["durations"]),
        }
        for route, bucket in routes.items()
    ]
    route_rows.sort(key=lambda row: (-row["count"], row["route"]))

    key_metrics = {
        alias: next((row for row in route_rows if row["route"] == route), None)
        for alias, route in KEY_ROUTES.items()
    }

    client_path = directory / CLIENT_LOG_FILENAME
    client_in_window = 0
    client_by_kind: dict[str, int] = {}
    if client_path.is_file():
        for line in _tail_lines(client_path, METRICS_SCAN_MAX):
            record = _json_record(line)
            if record is None:
                continue
            stamp = _try_iso(str(record.get("ts") or record.get("received_at") or ""))
            if stamp is None or stamp < floor:
                continue
            client_in_window += 1
            kind = str(record.get("kind") or "unknown")
            client_by_kind[kind] = client_by_kind.get(kind, 0) + 1

    monitor_path = directory / COMPONENT_FILES["monitor"]
    monitor_latest: dict[str, Any] = {}
    monitor_exits: list[dict[str, Any]] = []
    if monitor_path.is_file():
        for line in _tail_lines(monitor_path, 400):
            record = _json_record(line)
            if record is None:
                continue
            event = str(record.get("event") or "")
            component = str(record.get("component") or "")
            if event == "sample" and component:
                monitor_latest[component] = record
            elif event == "exit_detected":
                monitor_exits.append(record)

    total = in_window
    return {
        "generated_at": now.isoformat(timespec="milliseconds"),
        "window_minutes": window,
        "access": {
            "file": str(access_path),
            "exists": access_path.is_file(),
            "scanned": scanned,
            "total": total,
            "errors_4xx": total_4xx,
            "errors_5xx": total_5xx,
            "error_rate": round((total_4xx + total_5xx) / total, 4) if total else 0.0,
            "latency_ms": _duration_stats(all_durations),
            "key": key_metrics,
            "routes": route_rows[:METRICS_ROUTE_CAP],
        },
        "client_errors": {"total": client_in_window, "by_kind": client_by_kind},
        "monitor": {"latest": monitor_latest, "recent_exits": monitor_exits[-5:]},
    }
