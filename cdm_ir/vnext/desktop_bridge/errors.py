"""Closed error codes for the desktop bridge HTTP envelope."""

from __future__ import annotations


CLOSED_CODES = frozenset({
    "bad_request",
    "not_found",
    "path_escape",
    "busy",
    "render_failed",
    "renderer_unavailable",
    "session_busy",
    "unknown_skill",
    "unknown_playbook",
    "bind_failed",
    "internal",
})

_STATUS = {
    "bad_request": 400,
    "not_found": 404,
    "path_escape": 400,
    "busy": 409,
    "render_failed": 500,
    "renderer_unavailable": 500,
    "session_busy": 409,
    "unknown_skill": 400,
    "unknown_playbook": 404,
    "bind_failed": 500,
    "internal": 500,
}


class BridgeError(Exception):
    def __init__(self, code: str, message: str, *, http_status: int | None = None) -> None:
        if code not in CLOSED_CODES:
            code = "internal"
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status if http_status is not None else _STATUS.get(code, 500)
        self.error_type = "BridgeError"
