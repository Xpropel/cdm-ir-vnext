"""HTTP chat/completions backend and LLMProvider extension (unittest, local fake server).

Covers WP0-1 in docs/llm-assisted-tools-architecture.md §6.3: fixed request parameters,
the wall-clock time budget over HTTP and HTTPS (slow DNS, connect, proxy tunnel, TLS
handshake, stalled uploads, trickled headers and bodies, keep-alive blank lines),
finish_reason / empty-content failures, HTTP error classification and the single
bounded retry, client-side schema validation, image encoding and hashing, key
redaction, the CDM_IR_REAL_LLM_DISABLED kill switch, and unchanged cursor/codex paths
(faked subprocess, no real CLI). Nothing here touches the network; the TLS cases need
the ``openssl`` command and skip without it.

Run::
    python -m unittest tests.test_llm_http_backend -v
"""

from __future__ import annotations

import base64
import contextlib
import email.utils
import http.client
import http.server
import io
import json
import logging
import os
import pickle
import shutil
import socket
import sqlite3
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator, Mapping
from unittest import mock

from PIL import Image, ImageDraw

from cdm_ir.llm import provider as provider_module
from cdm_ir.llm import runtime as llm_runtime
from cdm_ir.llm.backends import codex as codex_backend
from cdm_ir.llm.backends import cursor as cursor_backend
from cdm_ir.llm.backends import openai_http
from cdm_ir.llm.backends.codex import codex_command
from cdm_ir.llm.backends.cursor import cursor_command, cursor_prompt
from cdm_ir.llm.backends.openai_http import (
    HttpBackendError,
    ImageInput,
    invoke_openai_http,
)
from cdm_ir.llm.cache import cache_key, canonical_schema, request_key
from cdm_ir.llm.errors import LLMProviderError
from cdm_ir.llm.provider import LLMProvider, LLMRequest
from cdm_ir.llm.settings import (
    CODEX_MODEL,
    CURSOR_MODEL,
    DEFAULT_HTTP_MAX_TOKENS,
    DEFAULT_HTTP_TIMEOUT_S,
    MAX_CONCURRENT_INVOCATIONS,
    PROJECT_ROOT,
    normalize_backend,
    resolve_http_base_url,
    resolve_http_max_tokens,
    resolve_http_timeout,
    resolve_llm_settings,
)

FAKE_KEY = "sk-unit-7f3c9a1e5b2d4c6f8a0b1c2d3e4f5a6b"
ENV_FAKE_KEY = "sk-env-0a9b8c7d6e5f4a3b2c1d0e9f8a7b6c5d"
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answer"],
    "properties": {"answer": {"type": "integer"}},
}
SCHEMA_TEXT = json.dumps(SCHEMA, ensure_ascii=False, indent=2)
_SCRUBBED_ENV = (
    "CDM_IR_REAL_LLM_DISABLED",
    "CDM_IR_LIVE_EVENTS",
    "CDM_IR_LLM_BACKEND",
    "CDM_IR_LLM_MODEL",
    "CDM_IR_LLM_TIMEOUT_S",
    "CDM_IR_LLM_HTTP_TIMEOUT_S",
    "CDM_IR_LLM_HTTP_MAX_TOKENS",
    "CDM_IR_LLM_CACHE",
    "CDM_IR_LLM_CACHE_DIR",
    "DEEPSEEK_API_KEY",
    "CDM_PROVIDER_KEY_DEEPSEEK",
)


def completion(content: Any, *, finish_reason: Any = "stop") -> dict[str, Any]:
    return {
        "id": "chatcmpl-unit",
        "object": "chat.completion",
        "model": "deepseek-flash",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": 11,
            "completion_tokens": 3,
            "total_tokens": 14,
            "prompt_tokens_details": {"cached_tokens": 0},
        },
    }


def png_bytes(image: Image.Image) -> bytes:
    return encoded(image, "PNG")


def encoded(image: Image.Image, format: str) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=format)
    return buffer.getvalue()


def sent_images(request: Mapping[str, Any]) -> list[Image.Image]:
    parts = request["body"]["messages"][-1]["content"]
    return [
        Image.open(io.BytesIO(base64.b64decode(part["image_url"]["url"].split(",", 1)[1])))
        for part in parts
        if part["type"] == "image_url"
    ]


RawScript = Callable[[Any, threading.Event], None]
"""Writes a hand-made HTTP response to the handler's wfile; stops early once the event is set."""


def _answer() -> bytes:
    return json.dumps(completion('{"answer": 42}')).encode("utf-8")


def _drip(wfile: Any, stop: threading.Event, data: bytes, every_s: float = 0.05) -> None:
    for index in range(len(data)):
        if stop.wait(every_s):
            return
        wfile.write(data[index : index + 1])


def slow_headers(wfile: Any, stop: threading.Event) -> None:
    body = _answer()
    wfile.write(b"HTTP/1.1 200 OK\r\n")
    _drip(wfile, stop, b"X-Padding: " + b"." * 80 + b"\r\n")
    wfile.write(b"Content-Length: %d\r\n\r\n%s" % (len(body), body))


def slow_body(wfile: Any, stop: threading.Event) -> None:
    body = _answer()
    wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body))
    _drip(wfile, stop, body)


def slow_body_without_length(wfile: Any, stop: threading.Event) -> None:
    wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n")
    _drip(wfile, stop, _answer())


def keep_alive_lines(seconds: float) -> RawScript:
    """DeepSeek's non-streaming keep-alive: a blank line every 0.2 s, then the answer."""

    def script(wfile: Any, stop: threading.Event) -> None:
        wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n")
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            wfile.write(b"1\r\n\n\r\n")
            if stop.wait(0.2):
                return
        body = _answer()
        wfile.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body))

    return script


TRICKLED_RESPONSES = (
    ("slow headers", slow_headers, "while waiting for the response"),
    ("slow body", slow_body, "while reading the response"),
    ("body without length", slow_body_without_length, "while reading the response"),
    ("keep-alive blank lines", keep_alive_lines(8.0), "while reading the response"),
)


def cut_off_mid_body(wfile: Any, stop: threading.Event) -> None:
    body = _answer()
    wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body[:20]))


def black_hole_connect(waits: list[float]) -> Callable[[socket.socket, Any], None]:
    """``socket.connect`` to an address that never answers: wait out the timeout, then fail."""

    def connect(sock: socket.socket, address: Any) -> None:
        waits.append(sock.gettimeout())
        time.sleep(sock.gettimeout() or 0)
        raise TimeoutError("timed out")

    return connect


@contextlib.contextmanager
def client_sockets() -> Iterator[list[socket.socket]]:
    """Every socket, plain or TLS, the backend opens inside the block."""

    opened: list[socket.socket] = []

    class Tracked(openai_http._DeadlineSocket):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            opened.append(self)

    class TrackedTLS(openai_http._DeadlineSSLSocket):
        @classmethod
        def _create(cls, *args: Any, **kwargs: Any) -> ssl.SSLSocket:
            sock = super()._create(*args, **kwargs)
            opened.append(sock)
            return sock

    with mock.patch.object(openai_http, "_DeadlineSocket", Tracked), mock.patch.object(
        openai_http, "_DeadlineSSLSocket", TrackedTLS
    ):
        yield opened


class SilentPeer:
    """Accepts connections (and the TLS handshake) but never reads a byte of the request."""

    def __init__(self, tls_context: ssl.SSLContext | None = None) -> None:
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        # A small receive buffer keeps the amount a never-reading peer absorbs predictable.
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 64 * 1024)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen()
        self._listener.settimeout(0.05)
        self._held: list[socket.socket] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._accept, args=(tls_context,), daemon=True)
        self._thread.start()
        self.port = self._listener.getsockname()[1]

    def _accept(self, tls_context: ssl.SSLContext | None) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            conn.settimeout(5)
            try:
                self._held.append(
                    tls_context.wrap_socket(conn, server_side=True) if tls_context else conn
                )
            except OSError:
                conn.close()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        for conn in self._held:
            conn.close()
        self._listener.close()


def make_test_certificate(directory: Path) -> tuple[Path, Path] | None:
    """Self-signed certificate and key for 127.0.0.1, or ``None`` without an openssl command."""

    openssl = shutil.which("openssl")
    if openssl is None:
        return None
    config = directory / "openssl.cnf"
    config.write_text(
        "[req]\nprompt = no\ndistinguished_name = dn\nx509_extensions = ext\n"
        "[dn]\nCN = 127.0.0.1\n"
        "[ext]\nsubjectAltName = IP:127.0.0.1\nbasicConstraints = critical, CA:TRUE\n"
        "keyUsage = critical, digitalSignature, keyCertSign\n"
        "subjectKeyIdentifier = hash\nauthorityKeyIdentifier = keyid:always\n",
        encoding="utf-8",
    )
    certificate, key = directory / "cert.pem", directory / "key.pem"
    result = subprocess.run(
        [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
         "-keyout", str(key), "-out", str(certificate), "-config", str(config)],
        capture_output=True,
        timeout=60,
    )
    return (certificate, key) if result.returncode == 0 and certificate.is_file() else None


@dataclass
class Reply:
    status: int = 200
    body: Any = None
    delay_s: float = 0.0
    headers: Mapping[str, str] = field(default_factory=dict)
    echo_auth: bool = False
    raw: RawScript | None = None


class _QuietHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass


class FakeChatServer:
    """Loopback chat/completions endpoint that records requests and plays scripted replies."""

    def __init__(self, tls_context: ssl.SSLContext | None = None) -> None:
        self.requests: list[dict[str, Any]] = []
        self._replies: list[Reply] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - http.server naming
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                alpn = getattr(self.connection, "selected_alpn_protocol", lambda: None)()
                record = {
                    "path": self.path,
                    "headers": {key.casefold(): value for key, value in self.headers.items()},
                    "body": json.loads(raw or b"null"),
                    "alpn": alpn,
                }
                with fake._lock:
                    fake.requests.append(record)
                    reply = fake._replies.pop(0) if fake._replies else Reply()
                if reply.delay_s:
                    fake._stop.wait(reply.delay_s)
                if reply.raw is not None:
                    self.close_connection = True
                    try:
                        reply.raw(self.wfile, fake._stop)
                    except OSError:
                        pass
                    return
                payload = fake._payload(reply, record)
                try:
                    self.send_response(reply.status)
                    for name, value in reply.headers.items():
                        self.send_header(name, value)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except OSError:
                    pass

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._httpd = _QuietHTTPServer(("127.0.0.1", 0), Handler)
        self._scheme = "http"
        if tls_context is not None:
            self._httpd.socket = tls_context.wrap_socket(self._httpd.socket, server_side=True)
            self._scheme = "https"
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"{self._scheme}://127.0.0.1:{self._httpd.server_address[1]}"

    def push(self, *replies: Reply) -> None:
        with self._lock:
            self._replies.extend(replies)

    def close(self) -> None:
        self._stop.set()
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)

    @staticmethod
    def _payload(reply: Reply, record: Mapping[str, Any]) -> bytes:
        body = reply.body
        if reply.echo_auth:
            body = {"error": {"message": f"denied for {record['headers'].get('authorization')}"}}
        elif body is None:
            body = completion('{"answer": 42}')
        return body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")


class _HermeticCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in _SCRUBBED_ENV:
            os.environ.pop(name, None)
        # Never read the developer's real ~/.cdm-ir/credentials.json.
        os.environ["CDM_IR_HOME"] = str(self.tmp / "home")


class _HttpCase(_HermeticCase):
    BUDGET_S = 1.0
    SLACK_S = 0.5

    def setUp(self) -> None:
        super().setUp()
        self.server = FakeChatServer()
        self.addCleanup(self.server.close)
        backoff = mock.patch.object(openai_http, "RETRY_BACKOFF_S", 0.01)
        backoff.start()
        self.addCleanup(backoff.stop)

    def provider(self, **kwargs: Any) -> LLMProvider:
        kwargs.setdefault("backend", "deepseek")
        kwargs.setdefault("base_url", self.server.base_url)
        kwargs.setdefault("key_resolver", lambda: FAKE_KEY)
        kwargs.setdefault("cache_dir", self.tmp / "cache")
        return LLMProvider(**kwargs)

    def failure(self, provider: LLMProvider, prompt: str = "json please", **kwargs: Any) -> HttpBackendError:
        kwargs.setdefault("output_schema", SCHEMA)
        kwargs.setdefault("sample_index", 0)
        with self.assertRaises(HttpBackendError) as caught:
            provider.complete(prompt, **kwargs)
        return caught.exception

    def timed_failure(
        self, provider: LLMProvider, prompt: str = "json please", **kwargs: Any
    ) -> tuple[HttpBackendError, float]:
        started = time.monotonic()
        error = self.failure(provider, prompt, **kwargs)
        return error, time.monotonic() - started

    def assertGateIsFree(self) -> None:
        taken = 0
        while openai_http._HTTP_GATE.acquire(blocking=False):
            taken += 1
        for _ in range(taken):
            openai_http._HTTP_GATE.release()
        self.assertEqual(taken, MAX_CONCURRENT_INVOCATIONS)

    def assertNoLookupThreads(self) -> None:
        lookups = [thread for thread in threading.enumerate() if thread.name == "cdm-llm-dns"]
        for thread in lookups:
            thread.join(1.0)
        self.assertFalse([thread for thread in lookups if thread.is_alive()])

    def assertTricklesEndAtTheDeadline(self) -> None:
        for name, script, phase in TRICKLED_RESPONSES:
            with self.subTest(name):
                self.server.push(Reply(raw=script))
                with client_sockets() as opened:
                    error, elapsed = self.timed_failure(
                        self.provider(), f"json {name}", timeout_s=self.BUDGET_S
                    )

                self.assertEqual(error.kind, "timeout")
                self.assertIn(phase, str(error))
                self.assertGreater(elapsed, self.BUDGET_S - 0.1)
                self.assertLess(elapsed, self.BUDGET_S + self.SLACK_S)
                self.assertTrue(opened)
                self.assertEqual([sock.fileno() for sock in opened], [-1] * len(opened))
        self.assertGateIsFree()
        self.assertNoLookupThreads()

    def assertUploadWaitsOutTheBudget(self, base_url: str) -> None:
        budget_s = 1.5
        prompt = "json " + "x" * 16_000_000
        # Under a 0.3 s connect cap, a send that is not re-armed gives up long before
        # the deadline, so both an early and a late end are failures.
        with mock.patch.object(openai_http, "HTTP_CONNECT_TIMEOUT_S", 0.3), client_sockets() as opened:
            started = time.monotonic()
            with self.assertRaises(HttpBackendError) as caught:
                invoke_openai_http(
                    base_url=base_url,
                    model="deepseek-flash",
                    messages=[{"role": "user", "content": prompt}],
                    key_resolver=lambda: FAKE_KEY,
                    timeout_s=budget_s,
                    max_tokens=8,
                )
            elapsed = time.monotonic() - started

        self.assertEqual(caught.exception.kind, "timeout")
        self.assertIn("while sending the request", str(caught.exception))
        self.assertGreater(elapsed, budget_s - 0.1)
        self.assertLess(elapsed, budget_s + self.SLACK_S)
        self.assertEqual([sock.fileno() for sock in opened], [-1] * len(opened))
        self.assertGateIsFree()


class RequestShapeTest(_HttpCase):
    def test_body_carries_probe_fixed_parameters(self) -> None:
        response = self.provider().complete(
            "返回 json：答案", output_schema=SCHEMA, sample_index=0
        )

        self.assertEqual(len(self.server.requests), 1)
        request = self.server.requests[0]
        body = request["body"]
        self.assertEqual(request["path"], "/chat/completions")
        self.assertEqual(request["headers"]["authorization"], f"Bearer {FAKE_KEY}")
        self.assertEqual(request["headers"]["content-type"], "application/json")
        self.assertEqual(body["model"], "deepseek-flash")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertEqual(body["temperature"], 0)
        self.assertEqual(body["max_tokens"], DEFAULT_HTTP_MAX_TOKENS)
        self.assertIs(body["stream"], False)
        system, user = body["messages"]
        self.assertEqual(system["role"], "system")
        self.assertIn("json", system["content"])
        self.assertIn(SCHEMA_TEXT, system["content"])
        self.assertEqual(user, {"role": "user", "content": "返回 json：答案"})

        self.assertEqual(response.data, {"answer": 42})
        self.assertEqual(response.backend, "deepseek")
        self.assertEqual(response.reasoning_effort, "none")
        self.assertEqual(response.finish_reason, "stop")
        self.assertEqual(
            response.usage, {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14}
        )
        self.assertIsInstance(response.latency_ms, int)
        self.assertGreaterEqual(response.latency_ms, 0)
        self.assertFalse(response.cache_hit)

    def test_free_text_request_has_no_json_mode(self) -> None:
        self.server.push(Reply(body=completion("plain words")))

        response = self.provider().complete("say hello", sample_index=0)

        body = self.server.requests[0]["body"]
        self.assertNotIn("response_format", body)
        self.assertEqual(body["messages"], [{"role": "user", "content": "say hello"}])
        self.assertEqual((response.text, response.data), ("plain words", None))

    def test_json_mode_requires_the_word_json(self) -> None:
        with self.assertRaises(ValueError):
            invoke_openai_http(
                base_url=self.server.base_url,
                model="deepseek-flash",
                messages=[{"role": "user", "content": "answer please"}],
                key_resolver=lambda: FAKE_KEY,
                timeout_s=5,
                max_tokens=16,
            )
        self.assertEqual(self.server.requests, [])

    def test_base_url_must_be_https_or_loopback(self) -> None:
        for url in (
            "http://api.example.com",
            "https://user:pw@api.example.com",
            "ftp://x",
            "https://api.example.com/v1?key=sk-oops",
            "https://api.example.com/v1#frag",
            "https://api.example.com/v1?",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.provider(base_url=url)

    def test_complete_many_forwards_images(self) -> None:
        image = ImageInput(png_bytes(Image.new("RGB", (8, 8), (10, 20, 30))))
        requests = [
            LLMRequest(f"json item {index}", SCHEMA, 0, images=(image,), timeout_s=5)
            for index in range(2)
        ]

        with contextlib.redirect_stdout(io.StringIO()):
            results = self.provider().complete_many(requests)

        self.assertTrue(all(result.data == {"answer": 42} for result in results))
        for request in self.server.requests:
            parts = request["body"]["messages"][-1]["content"]
            self.assertEqual([part["type"] for part in parts], ["text", "image_url"])

    def test_complete_many_forwards_request_timeouts(self) -> None:
        self.server.push(*[Reply(delay_s=1.0)] * 3)
        provider = self.provider()

        [single] = provider.complete_many([LLMRequest("json single", SCHEMA, 0, timeout_s=0.3)])
        with contextlib.redirect_stdout(io.StringIO()):
            pooled = provider.complete_many(
                [LLMRequest(f"json pooled {index}", SCHEMA, 0, timeout_s=0.3) for index in range(2)]
            )

        for result in (single, *pooled):
            self.assertIsInstance(result, HttpBackendError)
            self.assertEqual(result.kind, "timeout")

    def test_explicit_timeouts_count_time_queued_in_complete_many(self) -> None:
        self.server.push(Reply(delay_s=0.6), Reply(delay_s=0.6))
        requests = [LLMRequest(f"json queued {index}", SCHEMA, 0, timeout_s=1.0) for index in range(2)]

        with contextlib.redirect_stdout(io.StringIO()):
            first, second = self.provider().complete_many(requests, max_workers=1)

        self.assertEqual(first.data, {"answer": 42})
        self.assertIsInstance(second, HttpBackendError)
        self.assertEqual(second.kind, "timeout")

    def test_default_budget_starts_when_each_queued_item_runs(self) -> None:
        os.environ["CDM_IR_LLM_HTTP_TIMEOUT_S"] = "1.0"
        self.server.push(*[Reply(delay_s=0.6)] * 4)
        requests = [LLMRequest(f"json default {index}", SCHEMA, 0) for index in range(4)]

        with contextlib.redirect_stdout(io.StringIO()):
            results = self.provider().complete_many(requests, max_workers=2)

        self.assertEqual([getattr(result, "kind", "ok") for result in results], ["ok"] * 4)


class FailureTest(_HttpCase):
    def test_timeout_is_honoured_without_retry(self) -> None:
        self.server.push(Reply(delay_s=3.0))

        started = time.monotonic()
        error = self.failure(self.provider(), timeout_s=0.5)

        self.assertEqual(error.kind, "timeout")
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(len(self.server.requests), 1)

    def test_default_timeout_comes_from_environment(self) -> None:
        self.assertEqual(resolve_http_timeout(), DEFAULT_HTTP_TIMEOUT_S)
        os.environ["CDM_IR_LLM_HTTP_TIMEOUT_S"] = "0.4"
        self.server.push(Reply(delay_s=3.0))

        started = time.monotonic()
        error = self.failure(self.provider())

        self.assertEqual(error.kind, "timeout")
        self.assertLess(time.monotonic() - started, 1.5)

    def test_finish_reason_length_is_a_failure_and_not_cached(self) -> None:
        provider = self.provider()
        self.server.push(Reply(body=completion("", finish_reason="length")))

        self.assertEqual(self.failure(provider).kind, "truncated")
        provider.complete("json please", output_schema=SCHEMA, sample_index=0)
        self.assertEqual(len(self.server.requests), 2)

    def test_empty_content_and_other_finish_reasons_fail(self) -> None:
        cases = (
            (completion("   "), "empty"),
            (completion(None), "empty"),
            (completion('{"answer": 1}', finish_reason="content_filter"), "incomplete"),
            (completion('{"answer": 1}', finish_reason=None), "incomplete"),
        )
        for index, (body, kind) in enumerate(cases):
            with self.subTest(kind=kind, index=index):
                self.server.push(Reply(body=body))
                self.assertEqual(self.failure(self.provider(), f"json {index}").kind, kind)

    def test_http_statuses_are_classified_and_not_retried(self) -> None:
        cases = ((400, "bad_request"), (401, "auth"), (402, "payment"), (403, "auth"),
                 (404, "bad_request"), (422, "bad_request"), (418, "http_error"))
        for status, kind in cases:
            with self.subTest(status=status):
                before = len(self.server.requests)
                self.server.push(Reply(status, {"error": {"message": f"nope {status}"}}))
                error = self.failure(self.provider(), f"json {status}")
                self.assertEqual((error.kind, error.status), (kind, status))
                self.assertIn(f"nope {status}", str(error))
                self.assertEqual(len(self.server.requests) - before, 1)

    def test_rate_limit_is_retried_once(self) -> None:
        self.server.push(Reply(429, {"error": {"message": "slow down"}}), Reply())

        response = self.provider().complete("json please", output_schema=SCHEMA, sample_index=0)

        self.assertEqual(response.data, {"answer": 42})
        self.assertEqual(len(self.server.requests), 2)

    def test_server_errors_are_retried_once_then_raise(self) -> None:
        self.server.push(Reply(500), Reply(503))

        error = self.failure(self.provider())

        self.assertEqual((error.kind, error.status), ("server_error", 503))
        self.assertEqual(len(self.server.requests), 2)

    def test_no_retry_when_the_budget_cannot_cover_it(self) -> None:
        self.server.push(Reply(429, headers={"Retry-After": "30"}))
        self.assertEqual(self.failure(self.provider(), "json a", timeout_s=5).kind, "rate_limited")
        self.server.push(Reply(503))
        self.assertEqual(self.failure(self.provider(), "json b", timeout_s=1).kind, "server_error")
        self.assertEqual(len(self.server.requests), 2)

    def test_connect_timeout_is_retried_once(self) -> None:
        original = openai_http._DeadlineHTTPConnection.connect
        connects: list[int] = []

        def flaky_connect(connection: Any) -> None:
            connects.append(1)
            if len(connects) == 1:
                raise TimeoutError("timed out")
            original(connection)

        with mock.patch.object(openai_http._DeadlineHTTPConnection, "connect", flaky_connect):
            response = self.provider().complete("json please", output_schema=SCHEMA, sample_index=0)

        self.assertEqual(response.data, {"answer": 42})
        self.assertEqual((len(connects), len(self.server.requests)), (2, 1))

    def test_connection_refused_is_network_and_not_retried(self) -> None:
        closed = FakeChatServer()
        url = closed.base_url
        closed.close()

        error = self.failure(self.provider(base_url=url))

        self.assertEqual(error.kind, "network")

    def test_redirects_are_not_followed(self) -> None:
        self.server.push(Reply(302, {}, headers={"Location": f"{self.server.base_url}/elsewhere"}))

        error = self.failure(self.provider())

        self.assertEqual((error.kind, error.status), ("http_error", 302))
        self.assertEqual(len(self.server.requests), 1)

    def test_malformed_envelopes_raise(self) -> None:
        cases = (
            b"not json",
            {"choices": []},
            {"choices": [{"finish_reason": "stop"}]},
            {"choices": [{"message": {"content": ["x"]}, "finish_reason": "stop"}]},
        )
        for index, body in enumerate(cases):
            with self.subTest(index=index):
                self.server.push(Reply(body=body))
                self.assertEqual(self.failure(self.provider(), f"json {index}").kind, "malformed")

    def test_schema_invalid_output_raises_and_is_not_cached(self) -> None:
        provider = self.provider()
        self.server.push(Reply(body=completion('{"answer": "forty-two"}')))

        error = self.failure(provider)

        self.assertIsInstance(error, LLMProviderError)
        self.assertEqual(error.kind, "schema_mismatch")
        self.assertIn("answer", str(error))
        self.assertEqual(provider.complete("json please", output_schema=SCHEMA, sample_index=0).data, {"answer": 42})
        self.assertEqual(len(self.server.requests), 2)

    def test_non_json_output_raises_invalid_json(self) -> None:
        self.server.push(Reply(body=completion('```json\n{"answer": 1}\n```')))

        self.assertEqual(self.failure(self.provider()).kind, "invalid_json")

    def test_invalid_schema_fails_before_any_request(self) -> None:
        with self.assertRaises(ValueError):
            self.provider().complete("json", output_schema={"type": "no-such-type"}, sample_index=0)
        self.assertEqual(self.server.requests, [])

    def test_hostile_json_is_an_invalid_output_not_a_crash(self) -> None:
        numbers = {"type": "object", "properties": {"answer": {"type": "number"}}}
        cases = {
            "nan": ('{"answer": NaN}', numbers),
            "infinity": ('{"answer": -Infinity}', numbers),
            "deep nesting": ('{"answer": ' + "[" * 100_000 + "]" * 100_000 + "}", SCHEMA),
        }
        if 0 < getattr(sys, "get_int_max_str_digits", lambda: 0)() < 5000:
            cases["huge integer"] = ('{"answer": ' + "9" * 5000 + "}", SCHEMA)
        for name, (content, schema) in cases.items():
            with self.subTest(name):
                self.server.push(Reply(body=completion(content)))
                error = self.failure(self.provider(), f"json {name}", output_schema=schema)
                self.assertIsInstance(error, LLMProviderError)
                self.assertEqual(error.kind, "invalid_json")

    def test_connection_dropped_mid_body_is_a_network_failure(self) -> None:
        self.server.push(Reply(raw=cut_off_mid_body))

        error = self.failure(self.provider())

        self.assertEqual(error.kind, "network")
        self.assertIn("reading the response", str(error))
        self.assertEqual(len(self.server.requests), 1)

    def test_insufficient_system_resource_is_a_retried_server_error(self) -> None:
        overloaded = completion("", finish_reason="insufficient_system_resource")
        self.server.push(Reply(body=overloaded), Reply())

        response = self.provider().complete("json please", output_schema=SCHEMA, sample_index=0)

        self.assertEqual(response.data, {"answer": 42})
        self.server.push(Reply(body=overloaded), Reply(body=overloaded))
        error = self.failure(self.provider(), "json again")
        self.assertEqual((error.kind, error.status), ("server_error", None))
        self.assertEqual(len(self.server.requests), 4)

    def test_retry_after_may_be_an_http_date(self) -> None:
        later = email.utils.formatdate(time.time() + 30, usegmt=True)
        earlier = email.utils.formatdate(time.time() - 60, usegmt=True)
        self.assertAlmostEqual(openai_http._retry_after({"Retry-After": later}), 30, delta=1.5)
        self.assertEqual(openai_http._retry_after({"Retry-After": earlier}), 0.0)
        self.assertIsNone(openai_http._retry_after({"Retry-After": "soon"}))
        self.server.push(Reply(429, headers={"Retry-After": later}))

        error = self.failure(self.provider(), timeout_s=5)

        self.assertEqual(error.kind, "rate_limited")
        self.assertAlmostEqual(error.retry_after_s, 30, delta=1.5)
        self.assertEqual(len(self.server.requests), 1)

    def test_response_over_8_mib_is_malformed(self) -> None:
        answer = json.dumps(completion('{"answer": 42}')).encode("utf-8")
        self.server.push(Reply(body=answer + b" " * (8 * 1024 * 1024 + 1 - len(answer))))

        error = self.failure(self.provider())

        self.assertEqual(error.kind, "malformed")
        self.assertIn("exceeds", str(error))


class DeadlineTest(_HttpCase):
    """``timeout_s`` bounds the whole call in wall-clock time, however the peer paces it."""

    def test_trickled_responses_end_at_the_deadline(self) -> None:
        self.assertTricklesEndAtTheDeadline()

    def test_upload_to_a_peer_that_never_reads_ends_at_the_deadline(self) -> None:
        peer = SilentPeer()
        self.addCleanup(peer.close)

        self.assertUploadWaitsOutTheBudget(f"http://127.0.0.1:{peer.port}")

    def test_keep_alive_lines_before_the_answer_are_harmless(self) -> None:
        self.server.push(Reply(raw=keep_alive_lines(0.6)))

        response = self.provider().complete(
            "json please", output_schema=SCHEMA, sample_index=0, timeout_s=5
        )

        self.assertEqual(response.data, {"answer": 42})

    def test_answer_slower_than_the_connect_cap_still_arrives(self) -> None:
        self.server.push(Reply(delay_s=1.0))

        with mock.patch.object(openai_http, "HTTP_CONNECT_TIMEOUT_S", 0.3):
            response = self.provider().complete(
                "json please", output_schema=SCHEMA, sample_index=0, timeout_s=5
            )

        self.assertEqual(response.data, {"answer": 42})
        self.assertEqual(len(self.server.requests), 1)

    def test_unreachable_host_is_capped_per_connect_and_retried_once(self) -> None:
        waits: list[float] = []

        with mock.patch.object(openai_http, "HTTP_CONNECT_TIMEOUT_S", 0.3), mock.patch.object(
            socket.socket, "connect", black_hole_connect(waits)
        ):
            error, elapsed = self.timed_failure(self.provider(), timeout_s=3)

        self.assertEqual(error.kind, "timeout")
        self.assertIn("while connecting", str(error))
        self.assertEqual([round(wait, 3) for wait in waits], [0.3, 0.3])
        self.assertLess(elapsed, 1.2)
        self.assertEqual(self.server.requests, [])
        self.assertGateIsFree()

    def test_every_resolved_address_shares_the_budget(self) -> None:
        waits: list[float] = []
        port = int(self.server.base_url.rsplit(":", 1)[1])
        address = socket.getaddrinfo("127.0.0.1", port, socket.AF_INET, socket.SOCK_STREAM)[0]

        with mock.patch.object(socket, "getaddrinfo", return_value=[address] * 3), mock.patch.object(
            socket.socket, "connect", black_hole_connect(waits)
        ):
            error, elapsed = self.timed_failure(self.provider(), timeout_s=self.BUDGET_S)

        self.assertEqual(error.kind, "timeout")
        self.assertLess(elapsed, self.BUDGET_S + self.SLACK_S)
        self.assertLessEqual(sum(waits), self.BUDGET_S + 0.01)

    def test_stalled_dns_lookup_is_abandoned_at_the_deadline(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)

        def stalled_lookup(*args: Any, **kwargs: Any) -> Any:
            release.wait(30)
            raise socket.gaierror("lookup abandoned by the test")

        provider = self.provider(base_url=self.server.base_url.replace("127.0.0.1", "localhost"))
        with mock.patch.object(socket, "getaddrinfo", stalled_lookup):
            error, elapsed = self.timed_failure(provider, timeout_s=0.5)

        self.assertEqual(error.kind, "timeout")
        self.assertIn("in the DNS lookup", str(error))
        self.assertLess(elapsed, 0.5 + self.SLACK_S)
        self.assertEqual(self.server.requests, [])
        self.assertGateIsFree()

    def stuck_resolver(self) -> list[str]:
        """Patch ``getaddrinfo`` to hang until cleanup; returns the hosts looked up."""

        release = threading.Event()
        lookups: list[str] = []

        def stuck(host: str, *args: Any, **kwargs: Any) -> Any:
            lookups.append(host)
            release.wait(30)
            raise socket.gaierror("released by the test")

        patch = mock.patch.object(socket, "getaddrinfo", stuck)
        patch.start()
        self.addCleanup(release.set)
        self.addCleanup(patch.stop)
        return lookups

    def test_stuck_dns_lookup_is_capped_and_shared_by_the_retry(self) -> None:
        provider = self.provider(base_url=self.server.base_url.replace("127.0.0.1", "localhost"))
        lookups = self.stuck_resolver()

        with mock.patch.object(openai_http, "HTTP_CONNECT_TIMEOUT_S", 0.3):
            error, elapsed = self.timed_failure(provider, timeout_s=3)

        self.assertEqual(error.kind, "timeout")
        self.assertIn("in the DNS lookup", str(error))
        self.assertGreater(elapsed, 0.55)
        self.assertLess(elapsed, 1.2)
        self.assertEqual(lookups, ["localhost"])

    def test_concurrent_calls_share_one_stuck_dns_lookup(self) -> None:
        provider = self.provider(base_url=self.server.base_url.replace("127.0.0.1", "localhost"))
        lookups = self.stuck_resolver()
        requests = [LLMRequest(f"json stuck {index}", SCHEMA, 0, timeout_s=0.5) for index in range(4)]

        with contextlib.redirect_stdout(io.StringIO()):
            results = provider.complete_many(requests)

        self.assertEqual([getattr(result, "kind", None) for result in results], ["timeout"] * 4)
        self.assertEqual(lookups, ["localhost"])
        self.assertGateIsFree()

    def test_stalled_proxy_tunnel_is_capped_and_retried_once(self) -> None:
        # Never accepted, so the CONNECT request is never answered.
        proxy = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(proxy.close)
        for name in ("no_proxy", "NO_PROXY", "all_proxy", "ALL_PROXY", "HTTPS_PROXY"):
            os.environ.pop(name, None)
        os.environ["https_proxy"] = f"http://127.0.0.1:{proxy.getsockname()[1]}"

        with mock.patch.object(openai_http, "HTTP_CONNECT_TIMEOUT_S", 0.3):
            error, elapsed = self.timed_failure(
                self.provider(base_url="https://api.example.test"), timeout_s=3
            )

        self.assertEqual(error.kind, "timeout")
        self.assertIn("timed out while opening the proxy tunnel", str(error))
        self.assertGreater(elapsed, 0.55)
        self.assertLess(elapsed, 1.2)
        self.assertGateIsFree()

    def test_stalled_tls_handshake_is_capped_and_retried_once(self) -> None:
        # The kernel completes TCP handshakes for a listener that never accepts, so the
        # client's TLS hello goes unanswered.
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        provider = self.provider(base_url=f"https://127.0.0.1:{listener.getsockname()[1]}")

        with mock.patch.object(openai_http, "HTTP_CONNECT_TIMEOUT_S", 0.3):
            error, elapsed = self.timed_failure(provider, timeout_s=3)

        self.assertEqual(error.kind, "timeout")
        self.assertIn("timed out in the TLS handshake", str(error))
        self.assertGreater(elapsed, 0.55)
        self.assertLess(elapsed, 1.2)
        self.assertGateIsFree()

    def test_image_preparation_spends_the_budget(self) -> None:
        real = openai_http.prepare_image

        def slow_prepare(data: bytes) -> tuple[str, bytes]:
            time.sleep(0.4)
            return real(data)

        image = png_bytes(Image.new("RGB", (8, 8)))
        with mock.patch.object(openai_http, "prepare_image", slow_prepare):
            error, elapsed = self.timed_failure(self.provider(), images=[image], timeout_s=0.3)

        self.assertEqual(error.kind, "timeout")
        self.assertLess(elapsed, 0.3 + self.SLACK_S)
        self.assertEqual(self.server.requests, [])


class TlsTest(_HttpCase):
    """The production HTTPS connection class against a local TLS server."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._certificates = tempfile.TemporaryDirectory()
        cls.certificate = make_test_certificate(Path(cls._certificates.name))

    @classmethod
    def tearDownClass(cls) -> None:
        cls._certificates.cleanup()

    def setUp(self) -> None:
        super().setUp()
        if self.certificate is None:
            self.skipTest("needs the openssl command to make a certificate")
        self.server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.server_context.load_cert_chain(*self.certificate)
        self.server_context.set_alpn_protocols(["h2", "http/1.1"])
        self.server = FakeChatServer(tls_context=self.server_context)
        self.addCleanup(self.server.close)

    def trusting(self) -> Any:
        """Patch the backend to trust only the test certificate (verification stays on)."""

        trusted = openai_http._build_tls_context(cafile=str(self.certificate[0]))
        trusted.verify_flags |= ssl.VERIFY_X509_STRICT
        return mock.patch.object(openai_http, "_tls_context", lambda: trusted)

    def test_self_signed_certificate_is_refused(self) -> None:
        error = self.failure(self.provider())

        self.assertEqual(error.kind, "network")
        self.assertIn("TLS certificate verification failed", str(error))
        self.assertEqual(self.server.requests, [])

    def test_trusted_server_answering_after_the_connect_cap_succeeds(self) -> None:
        self.server.push(Reply(delay_s=0.6))

        with self.trusting(), mock.patch.object(openai_http, "HTTP_CONNECT_TIMEOUT_S", 0.3):
            response = self.provider().complete(
                "json please", output_schema=SCHEMA, sample_index=0, timeout_s=5
            )

        self.assertEqual(response.data, {"answer": 42})
        [request] = self.server.requests
        self.assertEqual(request["headers"]["authorization"], f"Bearer {FAKE_KEY}")
        self.assertEqual(request["alpn"], "http/1.1")

    def test_trickled_responses_end_at_the_deadline(self) -> None:
        with self.trusting():
            self.assertTricklesEndAtTheDeadline()

    def test_upload_to_a_peer_that_never_reads_ends_at_the_deadline(self) -> None:
        peer = SilentPeer(self.server_context)
        self.addCleanup(peer.close)

        with self.trusting():
            self.assertUploadWaitsOutTheBudget(f"https://127.0.0.1:{peer.port}")


class CacheAndImageTest(_HttpCase):
    def test_explicit_sample_index_zero_hits_the_cache(self) -> None:
        provider = self.provider()

        first = provider.complete("json please", output_schema=SCHEMA, sample_index=0)
        second = provider.complete("json please", output_schema=SCHEMA, sample_index=0)

        self.assertEqual(len(self.server.requests), 1)
        self.assertTrue(second.cache_hit)
        self.assertEqual((second.data, second.cache_key), (first.data, first.cache_key))
        self.assertEqual((second.usage, second.latency_ms, second.finish_reason), ({}, 0, "stop"))

    def test_omitted_sample_index_asks_again(self) -> None:
        provider = self.provider()

        first = provider.complete("json please", output_schema=SCHEMA)
        second = provider.complete("json please", output_schema=SCHEMA)

        self.assertEqual((first.sample_index, second.sample_index), (0, 1))
        self.assertFalse(second.cache_hit)
        self.assertEqual(len(self.server.requests), 2)

    def test_cached_answers_are_revalidated_on_read(self) -> None:
        provider = self.provider()
        provider.complete("json please", output_schema=SCHEMA, sample_index=0)
        database = next((self.tmp / "cache").glob("*.sqlite"))
        with contextlib.closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE llm_cache SET response_text = ?", ('{"answer": "x"}',))

        response = provider.complete("json please", output_schema=SCHEMA, sample_index=0)

        self.assertFalse(response.cache_hit)
        self.assertEqual(len(self.server.requests), 2)

    def test_image_hashes_enter_the_request_key(self) -> None:
        provider = self.provider()
        red = png_bytes(Image.new("RGB", (8, 8), (255, 0, 0)))
        blue = png_bytes(Image.new("RGB", (8, 8), (0, 0, 255)))

        with_red = provider.complete("json image", output_schema=SCHEMA, sample_index=0, images=[red])
        with_blue = provider.complete("json image", output_schema=SCHEMA, sample_index=0, images=[blue])
        again = provider.complete(
            "json image", output_schema=SCHEMA, sample_index=0, images=[ImageInput(red)]
        )
        text_only = provider.complete("json image", output_schema=SCHEMA, sample_index=0)

        self.assertNotEqual(with_red.cache_key, with_blue.cache_key)
        self.assertTrue(again.cache_hit)
        self.assertEqual(again.cache_key, with_red.cache_key)
        self.assertNotIn(text_only.cache_key, {with_red.cache_key, with_blue.cache_key})
        self.assertEqual(len(self.server.requests), 3)

    def test_image_is_flattened_on_white_and_downscaled_into_a_data_uri(self) -> None:
        source = Image.new("RGBA", (3200, 800), (0, 0, 0, 0))
        ImageDraw.Draw(source).rectangle([0, 0, 1599, 799], fill=(0, 0, 0, 255))

        self.provider().complete(
            "json read this", output_schema=SCHEMA, sample_index=0, images=[png_bytes(source)]
        )

        text_part, image_part = self.server.requests[0]["body"]["messages"][-1]["content"]
        self.assertEqual(text_part, {"type": "text", "text": "json read this"})
        url = image_part["image_url"]["url"]
        prefix = "data:image/png;base64,"
        self.assertTrue(url.startswith(prefix))
        sent = Image.open(io.BytesIO(base64.b64decode(url[len(prefix):])))
        self.assertEqual((sent.mode, sent.size), ("RGB", (1600, 400)))
        self.assertEqual(sent.getpixel((400, 200)), (0, 0, 0))
        self.assertEqual(sent.getpixel((1200, 200)), (255, 255, 255))

    def test_jpeg_stays_jpeg(self) -> None:
        buffer = io.BytesIO()
        Image.new("RGB", (40, 30), (200, 100, 50)).save(buffer, format="JPEG")

        self.provider().complete(
            "json photo", output_schema=SCHEMA, sample_index=0, images=[buffer.getvalue()]
        )

        url = self.server.requests[0]["body"]["messages"][-1]["content"][1]["image_url"]["url"]
        self.assertTrue(url.startswith("data:image/jpeg;base64,"))

    def test_images_are_refused_where_they_would_be_dropped(self) -> None:
        image = png_bytes(Image.new("RGB", (8, 8)))
        with self.assertRaises(LLMProviderError):
            self.provider(model="deepseek-v4-pro").complete(
                "json", output_schema=SCHEMA, sample_index=0, images=[image]
            )
        with self.assertRaises(LLMProviderError):
            LLMProvider(backend="cursor", use_cache=False).complete("json", images=[image])
        self.assertEqual(self.failure(self.provider(), images=[b"not an image"]).kind, "unsupported_image")
        with self.assertRaises(TypeError):
            self.provider().complete("json", images=[Path("image.png")])
        self.assertEqual(self.server.requests, [])

    def test_high_bit_depth_greyscale_keeps_ink_and_paper_apart(self) -> None:
        sixteen = Image.frombytes("I;16", (32, 32), struct.pack("<32H", *[4000] * 16, *[60000] * 16) * 32)
        wide = Image.new("I", (32, 32), 70000)
        wide.paste(1000, (0, 0, 16, 32))
        provider = self.provider()

        for name, image, format in (("16-bit", sixteen, "PNG"), ("32-bit", wide, "TIFF")):
            with self.subTest(name):
                provider.complete(
                    f"json {name} scan", output_schema=SCHEMA, sample_index=0, images=[encoded(image, format)]
                )
                [sent] = sent_images(self.server.requests[-1])
                self.assertLess(sent.getpixel((4, 16))[0], 40)
                self.assertGreater(sent.getpixel((28, 16))[0], 200)
        floating = encoded(Image.new("F", (8, 8), 0.5), "TIFF")
        error = self.failure(provider, "json float scan", images=[floating])
        self.assertEqual(error.kind, "unsupported_image")
        self.assertEqual(len(self.server.requests), 2)

    def test_instruction_and_image_preparation_enter_the_request_key(self) -> None:
        provider = self.provider()
        image = png_bytes(Image.new("RGB", (8, 8), (1, 2, 3)))

        def ask() -> Any:
            return provider.complete("json keyed", output_schema=SCHEMA, sample_index=0, images=[image])

        first = ask()
        with mock.patch.object(provider_module, "JSON_INSTRUCTION", "Reply in json only."):
            reworded = ask()
        with mock.patch.object(provider_module, "IMAGE_PREPARATION", {"version": -1}):
            reprepared = ask()

        self.assertEqual(len({first.cache_key, reworded.cache_key, reprepared.cache_key}), 3)
        self.assertTrue(ask().cache_hit)
        self.assertEqual(len(self.server.requests), 3)

    def test_image_bytes_stay_out_of_reprs(self) -> None:
        data = png_bytes(Image.new("RGB", (8, 8)))
        image = ImageInput(data)

        for text in (repr(image), repr(LLMRequest("json", None, 0, images=(image,)))):
            self.assertNotIn("PNG", text)
            self.assertIn(f"{len(data)} bytes", text)
            self.assertIn(image.sha256[:12], text)


class SecretAndSwitchTest(_HttpCase):
    def test_key_never_reaches_errors_logs_events_or_cache(self) -> None:
        events = self.tmp / "events.ndjson"
        os.environ["CDM_IR_LIVE_EVENTS"] = str(events)
        log_stream = io.StringIO()
        handler = logging.StreamHandler(log_stream)
        root = logging.getLogger()
        previous_level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.setLevel, previous_level)
        self.addCleanup(root.removeHandler, handler)
        self.server.push(
            Reply(401, echo_auth=True),
            Reply(400, echo_auth=True),
            Reply(500, echo_auth=True),
            Reply(500, echo_auth=True),
            Reply(429, echo_auth=True),
            Reply(),
            Reply(body=f"<html>Bearer {FAKE_KEY}</html>".encode()),
            Reply(body=completion('{"answer": 1}', finish_reason=FAKE_KEY)),
        )
        provider = self.provider()
        captured: list[str] = []
        stdout, stderr = io.StringIO(), io.StringIO()

        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            for index in range(6):
                try:
                    provider.complete(f"json case {index}", output_schema=SCHEMA, sample_index=0)
                except LLMProviderError as error:
                    captured += [str(error), repr(error), "".join(traceback.format_exception(error))]

        self.assertEqual(len(captured), 15)
        self.assertEqual(len(self.server.requests), 8)
        self.assertTrue(all(r["headers"]["authorization"] == f"Bearer {FAKE_KEY}" for r in self.server.requests))
        self.assertIn("***", captured[0])
        self.assertIn("llm_call_finished", events.read_text(encoding="utf-8"))
        blobs = [*captured, stdout.getvalue(), stderr.getvalue(), log_stream.getvalue()]
        blobs += [path.read_bytes().decode("utf-8", "replace") for path in self.tmp.rglob("*") if path.is_file()]
        for blob in blobs:
            self.assertNotIn(FAKE_KEY, blob)

    def test_default_key_resolver_is_lazy_and_reads_env_first(self) -> None:
        from cdm_ir.vnext import credentials

        os.environ["DEEPSEEK_API_KEY"] = ENV_FAKE_KEY
        with mock.patch.object(credentials, "resolve_api_key", wraps=credentials.resolve_api_key) as resolve:
            provider = self.provider(key_resolver=None)
            self.assertEqual(resolve.call_count, 0)
            provider.complete("json please", output_schema=SCHEMA, sample_index=0)

        resolve.assert_called_once_with("file:deepseek")
        self.assertEqual(self.server.requests[0]["headers"]["authorization"], f"Bearer {ENV_FAKE_KEY}")

    def test_missing_key_fails_before_any_request(self) -> None:
        error = self.failure(self.provider(key_resolver=None))

        self.assertEqual(error.kind, "credentials")
        self.assertIn("missing", str(error))
        self.assertEqual(self.server.requests, [])

    def test_malformed_key_is_refused_without_echoing_it(self) -> None:
        error = self.failure(self.provider(key_resolver=lambda: "sk-bad\x00key"))

        self.assertEqual(error.kind, "credentials")
        self.assertNotIn("sk-bad", str(error))
        self.assertEqual(self.server.requests, [])

    def test_kill_switch_blocks_http_calls_but_not_cache_hits(self) -> None:
        self.provider().complete("json cached", output_schema=SCHEMA, sample_index=0)
        os.environ["CDM_IR_REAL_LLM_DISABLED"] = "1"
        resolver = mock.Mock(return_value=FAKE_KEY)
        blocked = self.provider(key_resolver=resolver)

        self.assertEqual(self.failure(blocked, "json fresh").kind, "disabled")
        self.assertTrue(blocked.complete("json cached", output_schema=SCHEMA, sample_index=0).cache_hit)
        with self.assertRaises(HttpBackendError):
            invoke_openai_http(
                base_url=self.server.base_url,
                model="deepseek-flash",
                messages=[{"role": "user", "content": "json"}],
                key_resolver=resolver,
                timeout_s=5,
                max_tokens=16,
            )
        resolver.assert_not_called()
        self.assertEqual(len(self.server.requests), 1)

    def test_kill_switch_wins_before_images_are_decoded(self) -> None:
        os.environ["CDM_IR_REAL_LLM_DISABLED"] = "1"

        with mock.patch.object(openai_http, "prepare_image") as prepare:
            error = self.failure(self.provider(), images=[b"not an image"])

        self.assertEqual(error.kind, "disabled")
        prepare.assert_not_called()
        self.assertEqual(self.server.requests, [])

    def test_error_bodies_are_redacted_before_they_are_cut(self) -> None:
        straddling = {"error": {"message": "x" * 290 + f" {FAKE_KEY}"}}
        padded = (
            b'{"error": {"message": "'
            + b" " * (openai_http.MAX_ERROR_BODY_BYTES - 30)
            + f'Bearer {FAKE_KEY}"}}}}'.encode()
        )
        self.server.push(Reply(401, straddling), Reply(401, padded))

        errors = [self.failure(self.provider(), f"json {index}") for index in range(2)]

        self.assertEqual([error.kind for error in errors], ["auth", "auth"])
        self.assertIn("***", str(errors[0]))
        self.assertIn("not shown", str(errors[1]))
        for error in errors:
            self.assertNotIn("sk-unit", "".join(traceback.format_exception(error)))

    def test_global_http_debugging_never_prints_the_request(self) -> None:
        self.addCleanup(setattr, http.client.HTTPConnection, "debuglevel", 0)
        http.client.HTTPConnection.debuglevel = 1
        stdout = io.StringIO()

        with contextlib.redirect_stdout(stdout):
            self.provider().complete("json please", output_schema=SCHEMA, sample_index=0)

        self.assertEqual(stdout.getvalue(), "")
        attempt = openai_http._Attempt(openai_http._Deadline(1.0))
        for connection_class in (openai_http._DeadlineHTTPConnection, openai_http._DeadlineHTTPSConnection):
            connection = connection_class("127.0.0.1", attempt=attempt)
            connection.set_debuglevel(1)
            self.assertEqual(connection.debuglevel, 0)

    def test_resolver_failures_do_not_chain_the_original_exception(self) -> None:
        def leaky() -> str:
            raise RuntimeError(f"vault refused {FAKE_KEY}")

        error = self.failure(self.provider(key_resolver=leaky))

        self.assertEqual(error.kind, "credentials")
        self.assertIsNone(error.__context__)
        self.assertIsNone(error.__cause__)
        self.assertNotIn(FAKE_KEY, "".join(traceback.format_exception(error)))

    def test_backend_errors_survive_pickling(self) -> None:
        error = HttpBackendError("rate_limited", "slow down", status=429, retry_after_s=3.0)

        clone = pickle.loads(pickle.dumps(error))

        self.assertIs(type(clone), HttpBackendError)
        self.assertEqual(
            (clone.kind, str(clone), clone.status, clone.retry_after_s), ("rate_limited", "slow down", 429, 3.0)
        )

    def test_direct_calls_refuse_images_for_text_only_models(self) -> None:
        parts = ({"type": "text", "text": "json"}, {"type": "image_url", "image_url": {"url": "data:,"}})

        for content in (list(parts), parts):
            with self.subTest(type(content).__name__), self.assertRaises(LLMProviderError):
                invoke_openai_http(
                    base_url=self.server.base_url,
                    model="deepseek-v4-pro",
                    messages=[{"role": "user", "content": content}],
                    key_resolver=lambda: FAKE_KEY,
                    timeout_s=5,
                    max_tokens=16,
                    json_mode=False,
                )
        self.assertEqual(self.server.requests, [])


class SettingsTest(_HttpCase):
    def test_deepseek_backend_resolution(self) -> None:
        self.assertEqual(normalize_backend(" DeepSeek "), "deepseek")
        with self.assertRaisesRegex(ValueError, "deepseek"):
            normalize_backend("openai")
        os.environ["CDM_IR_LLM_BACKEND"] = "deepseek"
        settings = resolve_llm_settings()
        self.assertEqual((settings.backend, settings.model, settings.reasoning_effort),
                         ("deepseek", "deepseek-flash", "none"))
        from cdm_ir.vnext.http_provider import DEEPSEEK_BASE_URL

        self.assertEqual(resolve_http_base_url("deepseek"), DEEPSEEK_BASE_URL)
        self.assertEqual(LLMProvider(use_cache=False).base_url, DEEPSEEK_BASE_URL)

    def test_cli_model_override_stays_out_of_http_backends(self) -> None:
        os.environ["CDM_IR_LLM_MODEL"] = "gpt-5.5"
        self.assertEqual(resolve_llm_settings(backend="deepseek").model, "deepseek-flash")
        self.assertEqual(resolve_llm_settings(backend="codex").model, "gpt-5.5")
        provider = self.provider()
        provider.complete(
            "json please", output_schema=SCHEMA, sample_index=0, images=[png_bytes(Image.new("RGB", (8, 8)))]
        )
        self.assertEqual(provider.model, "deepseek-flash")
        self.assertEqual(self.server.requests[0]["body"]["model"], "deepseek-flash")

        os.environ["CDM_IR_LLM_BACKEND"] = "deepseek"
        os.environ["CDM_IR_LLM_MODEL"] = "deepseek-v4-pro"
        self.assertEqual(resolve_llm_settings().model, "deepseek-v4-pro")
        self.assertEqual(self.provider().model, "deepseek-v4-pro")
        self.assertEqual(self.provider(model="deepseek-flash").model, "deepseek-flash")

    def test_http_limits_fall_back_to_defaults(self) -> None:
        for raw in ("", "abc", "0", "-3", "inf", "nan"):
            with self.subTest(raw=raw):
                os.environ["CDM_IR_LLM_HTTP_TIMEOUT_S"] = raw
                os.environ["CDM_IR_LLM_HTTP_MAX_TOKENS"] = raw
                self.assertEqual(resolve_http_timeout(), DEFAULT_HTTP_TIMEOUT_S)
                self.assertEqual(resolve_http_max_tokens(), DEFAULT_HTTP_MAX_TOKENS)
        os.environ["CDM_IR_LLM_HTTP_MAX_TOKENS"] = "512"
        self.provider().complete("json please", output_schema=SCHEMA, sample_index=0)
        self.assertEqual(self.server.requests[0]["body"]["max_tokens"], 512)

    def test_http_backend_skips_the_working_directory_check(self) -> None:
        outside = self.tmp / "project-copy"
        outside.mkdir()

        provider = self.provider(workspace=outside)
        provider.complete("json please", output_schema=SCHEMA, sample_index=0)

        self.assertEqual(provider.workspace, outside.resolve())
        for backend in ("cursor", "codex"):
            with self.subTest(backend=backend), self.assertRaises(ValueError):
                LLMProvider(outside, backend=backend, use_cache=False)


class CliBackendRegressionTest(_HermeticCase):
    """Cursor and codex keep their commands, prompts, cache keys and lenient parsing."""

    def _patched(self, run: Any, **binaries: Path) -> contextlib.ExitStack:
        stack = contextlib.ExitStack()
        fake_subprocess = SimpleNamespace(
            run=run, PIPE=subprocess.PIPE, TimeoutExpired=subprocess.TimeoutExpired
        )
        stack.enter_context(mock.patch.object(llm_runtime, "subprocess", fake_subprocess))
        stack.enter_context(
            mock.patch.object(cursor_backend, "CURSOR_WORKSPACE", self.tmp / "cursor-workspace")
        )
        stack.enter_context(mock.patch.object(codex_backend, "RUNTIME_ROOT", self.tmp / "runtime"))
        stack.enter_context(
            mock.patch.object(cursor_backend, "resolve_cursor_binary", return_value=binaries["cursor"])
        )
        stack.enter_context(
            mock.patch.object(codex_backend, "resolve_codex_binary", return_value=binaries["codex"])
        )
        return stack

    def test_cursor_path_unchanged(self) -> None:
        calls: list[tuple[list[str], dict[str, Any]]] = []
        envelope = {"type": "result", "result": '```json\n{"answer": "not-an-int"}\n```'}

        def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(envelope), stderr="")

        binary = Path("/fake/agent")
        with self._patched(run, cursor=binary, codex=Path("/fake/codex")):
            provider = LLMProvider(backend="cursor", cache_dir=self.tmp / "cache")
            first = provider.complete("返回 JSON", output_schema=SCHEMA, sample_index=0)
            second = provider.complete("返回 JSON", output_schema=SCHEMA, sample_index=0)

        self.assertEqual(len(calls), 1)
        command, kwargs = calls[0]
        workspace = self.tmp / "cursor-workspace"
        self.assertEqual(command, cursor_command(binary=binary, model=CURSOR_MODEL, workspace=workspace))
        self.assertEqual(kwargs["input"], cursor_prompt("返回 JSON", SCHEMA_TEXT))
        self.assertEqual((kwargs["cwd"], kwargs["timeout"]), (workspace, 180.0))
        self.assertEqual(first.data, {"answer": "not-an-int"})
        self.assertEqual((first.backend, first.model, first.reasoning_effort), ("cursor", CURSOR_MODEL, "xhigh"))
        self.assertEqual((first.usage, first.finish_reason), ({}, ""))
        expected_key = cache_key(
            request_key(
                prompt="返回 JSON",
                schema_canonical=canonical_schema(SCHEMA_TEXT),
                model=CURSOR_MODEL,
                reasoning_effort="xhigh",
            ),
            0,
        )
        self.assertEqual(first.cache_key, expected_key)
        self.assertTrue(second.cache_hit)
        self.assertEqual(second.data, first.data)

    def test_codex_path_unchanged(self) -> None:
        calls: list[tuple[list[str], dict[str, Any], Path, Path, str]] = []

        def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            final = Path(command[command.index("--output-last-message") + 1])
            schema_path = Path(command[command.index("--output-schema") + 1])
            calls.append((list(command), kwargs, final, schema_path, schema_path.read_text(encoding="utf-8")))
            final.write_text('{"answer": 7}\n', encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        binary = Path("/fake/codex")
        with self._patched(run, cursor=Path("/fake/agent"), codex=binary):
            provider = LLMProvider(backend="codex", cache_dir=self.tmp / "cache")
            response = provider.complete("返回 JSON", output_schema=SCHEMA, sample_index=0)

        command, kwargs, final, schema_path, schema_seen = calls[0]
        self.assertEqual(provider.workspace, PROJECT_ROOT.resolve())
        self.assertEqual(
            command,
            codex_command(
                binary=binary,
                model=CODEX_MODEL,
                reasoning_effort="high",
                workspace=provider.workspace,
                final_message_path=final,
                schema_path=schema_path,
            ),
        )
        self.assertEqual((kwargs["input"], kwargs["cwd"]), ("返回 JSON", provider.workspace))
        self.assertEqual(schema_seen, SCHEMA_TEXT)
        self.assertTrue(final.is_relative_to(self.tmp / "runtime"))
        self.assertEqual((response.text, response.data), ('{"answer": 7}', {"answer": 7}))
        self.assertEqual((response.backend, response.model, response.reasoning_effort), ("codex", CODEX_MODEL, "high"))

    def test_cli_kill_switch_and_settings_unchanged(self) -> None:
        os.environ["CDM_IR_REAL_LLM_DISABLED"] = "1"
        run = mock.Mock()
        with self._patched(run, cursor=Path("/fake/agent"), codex=Path("/fake/codex")):
            for backend in ("cursor", "codex"):
                with self.subTest(backend=backend):
                    provider = LLMProvider(backend=backend, cache_dir=self.tmp / "cache")
                    with self.assertRaisesRegex(LLMProviderError, "CLI execution is disabled"):
                        provider.complete("anything")
        run.assert_not_called()
        self.assertEqual(normalize_backend("cursor-agent"), "cursor")
        self.assertEqual(normalize_backend("codex-cli"), "codex")
        os.environ["CDM_IR_LLM_MODEL"] = "custom-model"
        self.assertEqual(resolve_llm_settings(backend="codex").model, "custom-model")


if __name__ == "__main__":
    unittest.main()
