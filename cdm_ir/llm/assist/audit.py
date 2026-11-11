"""Assist audit log (§3.13): append-only JSONL at a path chosen by the caller.

One ``AssistCall`` line per model request or cache read, one ``AssistRun``
line per run, one ``AssistVisionCheck`` line per image self-check. A call line
says the thinking level and output budget (``thinking``, ``max_tokens``) the
request ran at, null for a provider that runs at its own settings. Records
never contain prompt text, raw responses or keys: the raw response stays in
the cache under ``request_hash``. Credential fields (API keys, Authorization,
headers, cookies, tokens) are dropped at any depth, and every string goes
through the redactor. With ``CDM_IR_ASSIST_TRACE=1`` the runner also writes the
full prompt and response to ``<trace_dir>/<hash>.json`` for debugging, under
the same rules.
"""

from __future__ import annotations

import datetime as _datetime
import json
import re
import threading
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Callable, Mapping

from .contract import plain


RECORD_CALL = "AssistCall"
RECORD_RUN = "AssistRun"
RECORD_VISION_CHECK = "AssistVisionCheck"
AUDIT_SCHEMA_VERSION = "1.0.0"
_EXCLUDED_KEYS = frozenset({"prompt", "messages", "response", "response_text"})
# Matched case-blind with "-" read as "_"; dropped at any depth of a record or trace.
_SECRET_KEYS = frozenset({
    "api_key", "apikey", "x_api_key", "authorization", "proxy_authorization", "headers",
    "cookie", "set_cookie", "secret", "client_secret", "token", "access_token", "refresh_token", "password",
})
_ASSIGNED = r"""["']?\s*[:=]\s*["']?"""  # a key's ":" or "=", in a header, a query, JSON or a repr
_VALUE = r"""[^\s"',;}&]+"""
_SECRET_PATTERNS = (
    (re.compile(r"(?i)\bBearer\s+\S+"), "Bearer ***"),
    (re.compile(r"sk-[A-Za-z0-9_-]{8,}"), "sk-***"),
    (
        re.compile(rf"(?i)(?<![a-z0-9])((?:proxy-)?authorization{_ASSIGNED})(?:(?:Bearer|Basic|Token|Digest)\s+)?{_VALUE}"),
        r"\1***",
    ),
    (
        re.compile(
            rf"(?i)(?<![a-z0-9])((?:(?:x-)?api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password)"
            rf"{_ASSIGNED}){_VALUE}"
        ),
        r"\1***",
    ),
    (re.compile(rf"(?i)([?&](?:key|token){_ASSIGNED}){_VALUE}"), r"\1***"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@"), r"\1***@"),
)
_WRITE_LOCK = threading.Lock()


def scrub_secrets(text: str) -> str:
    """Best-effort default redactor; the capability layer passes the credential-aware one."""

    out = str(text or "")
    for pattern, replacement in _SECRET_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def utc_now() -> str:
    return _datetime.datetime.now(_datetime.timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class AssistCallContext:
    """Who asked: written into every audit record."""

    project_ref: str | None = None
    session_ref: str | None = None
    action_id: str | None = None
    capability_id: str | None = None

    def merged(self, override: "AssistCallContext | None") -> "AssistCallContext":
        if override is None:
            return self
        return AssistCallContext(
            **{
                item.name: getattr(override, item.name)
                if getattr(override, item.name) is not None
                else getattr(self, item.name)
                for item in fields(self)
            }
        )

    def to_record(self) -> dict[str, Any]:
        return {item.name: getattr(self, item.name) for item in fields(self)}


class AssistAuditLog:
    def __init__(
        self,
        path: str | Path,
        *,
        trace_dir: str | Path | None = None,
        redactor: Callable[[str], str] | None = None,
    ) -> None:
        self.path = Path(path)
        self.trace_dir = Path(trace_dir) if trace_dir is not None else self.path.parent / "trace"
        self._redactor = redactor

    def redact(self, text: str) -> str:
        text = str(text)
        if self._redactor is not None:
            text = str(self._redactor(text))
        return scrub_secrets(text)

    def append(self, record: Mapping[str, Any]) -> None:
        body = {
            key: value for key, value in plain(record).items() if key not in _EXCLUDED_KEYS
        }
        body.setdefault("schema_version", AUDIT_SCHEMA_VERSION)
        line = json.dumps(self._redact_strings(body), ensure_ascii=False, separators=(",", ":"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _WRITE_LOCK:
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(line + "\n")

    def write_trace(self, request_hash: str, payload: Mapping[str, Any]) -> Path:
        target = self.trace_dir / f"{request_hash.split(':', 1)[-1]}.json"
        text = json.dumps(self._redact_strings(plain(payload)), ensure_ascii=False, indent=2)
        self.trace_dir.mkdir(parents=True, exist_ok=True)
        target.write_text(text + "\n", encoding="utf-8")
        return target

    def read(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        return [
            json.loads(line)
            for line in self.path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def _redact_strings(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, dict):
            return {
                self.redact(str(key)): self._redact_strings(item)
                for key, item in value.items()
                if str(key).strip().casefold().replace("-", "_") not in _SECRET_KEYS
            }
        if isinstance(value, list):
            return [self._redact_strings(item) for item in value]
        return value


__all__ = [
    "AUDIT_SCHEMA_VERSION",
    "AssistAuditLog",
    "AssistCallContext",
    "RECORD_CALL",
    "RECORD_RUN",
    "RECORD_VISION_CHECK",
    "scrub_secrets",
    "utc_now",
]
