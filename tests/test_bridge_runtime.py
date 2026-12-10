"""Bridge runtime polish (unittest, temp dirs only).

Covers the provider catalog self-heal (re-probe when the cached result was
taken against another catalog, or is negative and older than the TTL), the
session event ledger's append cache, sheet rows carrying the title-block
number, the raised timeouts, the once-per-process plan re-intake for
plans parsed by an older parser, and session titles taken from what the user
typed rather than the context lines prepended to the turn.

Run::
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from cdm_ir.harness.events import EventType, SessionEventStore
from cdm_ir.vnext.provider_health import NEGATIVE_TTL_SECONDS, ProviderHealthCache

REGISTRY_CATALOG = {
    "providers": [
        {"id": "scripted", "kind": "scripted", "available": True},
        {"id": "qwen38-max", "kind": "openai_compat", "available": False},
    ],
    "source": "registry",
}
DSH_CATALOG = {
    "providers": [{"id": "deepseek", "kind": "deepseek", "available": True}],
    "source": "dsh",
}


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeProbe:
    """Records probe passes; ``live`` decides which ids come back available."""

    def __init__(self, live: set[str] | None = None) -> None:
        self.live = set(live or ())
        self.calls: list[list[str]] = []

    def __call__(self, targets) -> list[dict]:
        ids = [str(item["id"]) for item in targets]
        self.calls.append(ids)
        return [
            {"id": provider_id, "available": provider_id == "scripted" or provider_id in self.live,
             "reason": "ok" if provider_id in self.live else "unauthorized"}
            for provider_id in ids
        ]


class ProviderHealthCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.probe = FakeProbe()
        self.cache = ProviderHealthCache(probe_fn=self.probe, clock=self.clock)

    def stale(self, catalog: dict, *, negative: bool) -> bool:
        return self.cache.refresh_if_stale(
            catalog["providers"], catalog["source"], negative=negative,
            targets=lambda: catalog["providers"],
        )

    def test_probe_against_another_catalog_is_redone_at_once(self) -> None:
        self.cache.refresh(REGISTRY_CATALOG["providers"], source="registry")
        self.assertFalse(self.stale(REGISTRY_CATALOG, negative=False))
        self.assertTrue(self.stale(DSH_CATALOG, negative=True))
        self.assertEqual(self.probe.calls[-1], ["deepseek"])
        self.assertFalse(self.stale(DSH_CATALOG, negative=True))

    def test_negative_results_retry_after_the_ttl_only(self) -> None:
        self.cache.refresh(DSH_CATALOG["providers"], source="dsh")
        self.clock.now += NEGATIVE_TTL_SECONDS - 1
        self.assertFalse(self.stale(DSH_CATALOG, negative=True))
        self.clock.now += 1
        self.assertTrue(self.stale(DSH_CATALOG, negative=True))
        self.assertEqual(len(self.probe.calls), 2)
        self.clock.now += 3600
        self.assertFalse(self.stale(DSH_CATALOG, negative=False))

    def test_pending_cache_heals_when_the_boot_probe_never_finished(self) -> None:
        self.assertFalse(self.stale(DSH_CATALOG, negative=True))
        self.clock.now += NEGATIVE_TTL_SECONDS
        self.assertTrue(self.stale(DSH_CATALOG, negative=True))
        self.assertEqual(self.cache.status, "ready")

    def test_a_running_probe_is_not_stacked(self) -> None:
        release = threading.Event()
        started = threading.Event()

        def slow(targets):
            started.set()
            release.wait(5)
            return self.probe(targets)

        cache = ProviderHealthCache(probe_fn=slow, clock=self.clock)
        worker = threading.Thread(target=cache.refresh, args=(REGISTRY_CATALOG["providers"],))
        worker.start()
        self.assertTrue(started.wait(5))
        self.clock.now += 60
        self.assertFalse(cache.refresh_if_stale(
            DSH_CATALOG["providers"], "dsh", negative=True, targets=lambda: DSH_CATALOG["providers"],
        ))
        release.set()
        worker.join(5)
        self.assertEqual(len(self.probe.calls), 1)


class ProviderCatalogRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        from cdm_ir.vnext.server import BridgeApp

        self._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-providers-")
        root = Path(self._tmp.name)
        self.app = BridgeApp(outputs_dir=root / "outputs", runtime_dir=root / "runtime")
        self.clock = FakeClock()
        self.probe = FakeProbe()
        self.app.provider_health = ProviderHealthCache(probe_fn=self.probe, clock=self.clock)
        self.raw = REGISTRY_CATALOG
        patches = (
            mock.patch.object(self.app, "_raw_provider_catalog", side_effect=lambda: self.raw),
            mock.patch.object(self.app, "_settings_providers", return_value={"providers": []}),
            mock.patch("cdm_ir.vnext.provider_registry.load_provider_records", return_value={}),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def catalog_ids(self) -> list[str]:
        status, payload, _content_type = self.app.dispatch("GET", "/api/v1/providers", {}, None)
        self.assertEqual(status, 200)
        return [row["id"] for row in payload["result"]["providers"]]

    def test_catalog_heals_once_dsh_comes_up(self) -> None:
        self.app.providers_health(refresh=True)
        self.assertEqual(self.catalog_ids(), ["scripted"])
        self.raw, self.probe.live = DSH_CATALOG, {"deepseek"}
        self.assertEqual(self.catalog_ids(), ["deepseek"])
        self.assertEqual(self.catalog_ids(), ["deepseek"])
        self.assertEqual(len(self.probe.calls), 2)

    def test_empty_catalog_is_reprobed_after_the_ttl(self) -> None:
        self.raw = DSH_CATALOG
        self.app.providers_health(refresh=True)
        self.assertEqual(self.catalog_ids(), [])
        self.probe.live = {"deepseek"}
        self.clock.now += 1
        self.assertEqual(self.catalog_ids(), [])
        self.clock.now += NEGATIVE_TTL_SECONDS
        self.assertEqual(self.catalog_ids(), ["deepseek"])
        self.assertEqual(len(self.probe.calls), 2)


class SessionEventStoreCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-events-")
        self.path = Path(self._tmp.name) / "events.jsonl"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    @staticmethod
    def append(store: SessionEventStore, session_id: str, step: str):
        return store.append(
            session_id=session_id, turn_id="turn-1", step_id=step,
            event_type=EventType.DECISION, payload={"step": step},
        )

    def test_warm_appends_skip_the_rescan(self) -> None:
        store = SessionEventStore(self.path)
        with mock.patch.object(
            SessionEventStore, "_read_and_recover_descriptor",
            wraps=SessionEventStore._read_and_recover_descriptor,
        ) as scan:
            for step in ("a", "b", "c"):
                self.append(store, "s1", step)
            self.append(store, "s2", "a")
        self.assertEqual(scan.call_count, 1)
        events = list(SessionEventStore(self.path).iter_events())
        self.assertEqual([(item.session_id, item.sequence) for item in events],
                         [("s1", 1), ("s1", 2), ("s1", 3), ("s2", 1)])

    def test_other_writers_and_torn_tails_force_a_rescan(self) -> None:
        mine, other = SessionEventStore(self.path), SessionEventStore(self.path)
        self.append(mine, "s1", "a")
        foreign = self.append(other, "s1", "b")
        third = self.append(mine, "s1", "c")
        self.assertEqual((third.sequence, third.previous_event_hash), (3, foreign.event_hash))
        with self.path.open("ab") as stream:
            stream.write(b'{"event_id":"torn')
        fourth = self.append(mine, "s1", "d")
        self.assertEqual((fourth.sequence, fourth.previous_event_hash), (4, third.event_hash))
        self.assertEqual([item.sequence for item in mine.iter_events("s1")], [1, 2, 3, 4])

    def test_replaced_stream_is_not_trusted(self) -> None:
        store = SessionEventStore(self.path)
        self.append(store, "s1", "a")
        self.append(store, "s1", "b")
        replacement = self.path.with_name("replacement.jsonl")
        self.append(SessionEventStore(replacement), "s1", "x")
        os.replace(replacement, self.path)
        event = self.append(store, "s1", "c")
        self.assertEqual(event.sequence, 2)
        self.assertEqual([item.sequence for item in store.iter_events("s1")], [1, 2])


class SheetNumberTests(unittest.TestCase):
    def test_sheet_rows_carry_the_title_block_number(self) -> None:
        from cdm_ir.vnext.desktop_bridge.catalog import list_sheets

        with tempfile.TemporaryDirectory(prefix="cdm-ir-sheets-") as tmp:
            outputs = Path(tmp)
            packages = outputs / "demo" / "sheet-packages"
            packages.mkdir(parents=True)
            headers = {
                "6D8D4": {"title_block_drawing_number": "6/33"},
                "84944": {},
                "FRAME1": {},
            }
            for drawing, extra in headers.items():
                header = {"sheet_id": f"sheet:{drawing}", "drawing_number": drawing,
                          "title": drawing, "entity_count": 0, **extra, "entities": []}
                (packages / f"sheet-package-{drawing}.json").write_text(json.dumps(header), encoding="utf-8")
            contexts = outputs / "demo" / "documents" / "sheet_contexts.jsonl"
            contexts.parent.mkdir(parents=True)
            contexts.write_text(
                json.dumps({"drawing_number": "84944", "title_block_drawing_number": "1/33"}) + "\n",
                encoding="utf-8",
            )
            rows = {row["drawing_id"]: row for row in list_sheets(outputs, "demo")["sheets"]}
        self.assertEqual(rows["6D8D4"]["title_block_drawing_number"], "06/33")
        self.assertEqual(rows["84944"]["title_block_drawing_number"], "01/33")
        self.assertNotIn("title_block_drawing_number", rows["FRAME1"])
        self.assertEqual(rows["6D8D4"]["title"], "6D8D4")


class TimeoutTests(unittest.TestCase):
    def test_session_and_plan_intake_timeouts(self) -> None:
        from cdm_ir.capabilities.catalog import _catalog_specs
        from cdm_ir.vnext.desktop_bridge.sessions import DEFAULT_SESSION_TIMEOUT, TIMEOUT_MAX

        self.assertEqual(DEFAULT_SESSION_TIMEOUT, 900)
        self.assertEqual(TIMEOUT_MAX, 900)
        self.assertLessEqual(DEFAULT_SESSION_TIMEOUT, TIMEOUT_MAX)
        intake = next(spec for spec, _d, _e in _catalog_specs() if spec.capability_id == "plan.intake")
        self.assertEqual(intake.timeout_seconds, 300)

    def test_timeout_bounds_follow_the_constants(self) -> None:
        from cdm_ir.vnext.desktop_bridge.sessions import BridgeError, parse_timeout_seconds

        self.assertEqual(parse_timeout_seconds(900), 900)
        self.assertEqual(parse_timeout_seconds("600"), 600)
        with self.assertRaises(BridgeError) as raised:
            parse_timeout_seconds(901)
        self.assertIn("15-900", raised.exception.message)
        with self.assertRaises(BridgeError) as raised:
            parse_timeout_seconds(1.5)
        self.assertIn("15-900", raised.exception.message)


class DeepSeekFlashCatalogTests(unittest.TestCase):
    def test_v41_flash_runs_on_the_official_pi_ai_route(self) -> None:
        from cdm_ir.vnext.desktop_bridge.sessions import dsh_model_selection

        with mock.patch.dict(os.environ):
            os.environ.pop("DEEPSEEK_MODEL_MAP", None)
            # 官方直连路由自带 baseURL，provider 与 wire 模型 id 都用官方名字。
            self.assertEqual(dsh_model_selection("deepseek-v4-flash"), ("deepseek-v4-flash", "deepseek-flash"))
            self.assertEqual(dsh_model_selection("deepseek-v4-pro"), ("deepseek-v4-pro", "deepseek-v4-pro"))

    def test_a_gateway_gets_sessions_under_its_own_model_id(self) -> None:
        from cdm_ir.vnext.desktop_bridge.sessions import dsh_model_selection

        # 旧路由（llm-deepseek 的 deepseek-official）经网关时按 DEEPSEEK_MODEL_MAP 换成网关的模型名。
        with mock.patch.dict(os.environ, {"DEEPSEEK_MODEL_MAP": "deepseek-chat=gateway-chat-1017"}):
            self.assertEqual(dsh_model_selection("deepseek-chat"), ("deepseek-official", "gateway-chat-1017"))
        # 官方 pi-ai 路由直连 api.deepseek.com，不跟随网关改名。
        with mock.patch.dict(os.environ, {"DEEPSEEK_MODEL_MAP": "deepseek-flash=gateway-flash-1017"}):
            self.assertEqual(dsh_model_selection("deepseek-v4-flash"), ("deepseek-v4-flash", "deepseek-flash"))

    def test_official_pi_ai_routes_are_probed_direct_and_legacy_routes_follow_the_gateway(self) -> None:
        from cdm_ir.vnext import provider_health

        seen = []

        def probe(base_url, secret, model, *, timeout):
            seen.append((base_url, model))
            return True, "ok"

        native = {"id": "deepseek-v4-flash", "kind": "deepseek", "base_url": "https://api.deepseek.com",
                  "model": "deepseek-flash", "api_key_ref": "env:DEEPSEEK_API_KEY"}
        legacy = {"id": "deepseek-chat", "kind": "deepseek", "base_url": "https://api.deepseek.com",
                  "model": "deepseek-chat", "api_key_ref": "env:DEEPSEEK_API_KEY"}
        gateway = {"DEEPSEEK_BASE_URL": "https://gateway.example/v1",
                   "DEEPSEEK_MODEL_MAP": "deepseek-chat=gateway-chat-1017"}
        with mock.patch.object(provider_health, "resolve_probe_secret", return_value="sk-test"):
            with mock.patch.dict(os.environ, gateway):
                self.assertTrue(provider_health.probe_target(native, http_probe=probe)["available"])
                provider_health.probe_target(legacy, http_probe=probe)
            with mock.patch.dict(os.environ):
                for name in gateway:
                    os.environ.pop(name, None)
                provider_health.probe_target(native, http_probe=probe)
        self.assertEqual(seen, [
            ("https://api.deepseek.com", "deepseek-flash"),
            ("https://gateway.example/v1", "gateway-chat-1017"),
            ("https://api.deepseek.com", "deepseek-flash"),
        ])

    def test_registry_row_names_the_wire_model(self) -> None:
        from cdm_ir.vnext.provider_registry import catalog_providers

        row = next(item for item in catalog_providers() if item["id"] == "deepseek-v4-flash")
        self.assertEqual(row["display_name"], "DeepSeek V4.1 Flash")
        self.assertEqual(row["model"], "deepseek-flash")

    def test_host_rows_keep_the_native_route_name(self) -> None:
        from cdm_ir.vnext.provider_health import overlay_health

        rows = overlay_health(
            [
                {"id": "deepseek-v4-flash", "display_name": "DeepSeek V4.1 Flash（旧路由）", "kind": "deepseek"},
                {"id": "qwen38-max", "display_name": "Qwen 3.8 Max (intl)", "kind": "openai_compat"},
            ],
            {"deepseek-v4-flash": {"available": True}, "qwen38-max": {"available": True}},
        )
        self.assertEqual([row["display_name"] for row in rows], ["DeepSeek V4.1 Flash", "Qwen 3.8 Max (intl)"])


class FakeDshHost:
    """Records host RPCs in order; selectModel moves the global default like dsh does."""

    def __init__(self, runtime_dir: Path, default: tuple[str, str]) -> None:
        self.runtime_dir = runtime_dir
        self.default = default
        self.calls: list[tuple[str, ...]] = []
        self._minted = 0

    def host_describe(self, *, timeout: float | None = None) -> dict:
        self.calls.append(("host.describe",))
        return {"provider": self.default[0], "model": self.default[1]}

    def session_create(self, *, session_id=None, cwd=None, agent_preset=None) -> dict:
        self._minted += 1
        sid = session_id or f"carrier-{self._minted}"
        self.calls.append(("session.create", sid, f"default={self.default[0]}/{self.default[1]}"))
        return {"sessionId": sid}

    def session_select_model(self, session_id, provider, model, *, reasoning_effort=None) -> dict:
        self.calls.append(("session.selectModel", session_id, provider, model))
        self.default = (provider, model)
        selected = {"provider": provider, "model": model}
        if provider == "deepseek-v4-flash":
            selected["reasoningEffort"] = "high"
        return {"selected": selected}

    def session_cancel(self, session_id) -> dict:
        self.calls.append(("session.cancel", session_id))
        return {}

    def workspace_archive_session(self, session_id) -> dict:
        self.calls.append(("workspace.archiveSession", session_id))
        return {}


class DshModelRouteTests(unittest.TestCase):
    QWEN = ("qwen38-max", "qwen3.8-max")
    NATIVE = ("deepseek-v4-flash", "deepseek-flash")

    def setUp(self) -> None:
        from cdm_ir.vnext.desktop_bridge.sessions import SessionHub

        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.host = FakeDshHost(self.root, self.QWEN)
        self.write_host_record(pid=101, started="2026-11-10T00:00:00Z")
        hub = SessionHub.__new__(SessionHub)
        hub._dsh_host = self.host
        hub.runtime_dir = self.root
        hub._dsh_model_lock = threading.Lock()
        self.hub = hub

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_host_record(self, *, pid: int, started: str) -> None:
        (self.root / "dsh-host.json").write_text(
            json.dumps({"origin": "http://127.0.0.1:1", "pid": pid, "startedAt": started}), encoding="utf-8",
        )

    def session(self, provider: str = "deepseek-v4-flash", *, session_id: str = "desktop:demo:1", **extra):
        from cdm_ir.vnext.desktop_bridge.sessions import SessionState

        return SessionState(
            session_id=session_id, project_id="demo", drawing_id="d1", region_id=None,
            sheet_ref=None, disciplines=[], skill_ids=(), allowed_object_types=(),
            provider=provider, runtime_root=self.root, project_ref="p", **extra,
        )

    def test_create_moves_the_host_default_before_dsh_stamps_the_new_agent(self) -> None:
        session = self.session()
        self.hub._bind_dsh_session(session)
        self.assertEqual(self.host.calls, [
            ("host.describe",),
            ("session.create", "carrier-1", "default=qwen38-max/qwen3.8-max"),
            ("session.selectModel", "carrier-1", *self.NATIVE),
            ("session.cancel", "carrier-1"),
            ("workspace.archiveSession", "carrier-1"),
            ("session.create", "desktop:demo:1", "default=deepseek-v4-flash/deepseek-flash"),
            ("session.selectModel", "desktop:demo:1", *self.NATIVE),
        ])
        self.assertEqual(session.dsh_model, self.NATIVE)
        self.assertEqual(session.reasoning_effort, "high")

    def test_create_skips_the_carrier_when_the_default_already_matches(self) -> None:
        self.host.default = self.NATIVE
        self.hub._bind_dsh_session(self.session())
        self.assertEqual([call[0] for call in self.host.calls], ["host.describe", "session.create", "session.selectModel"])

    def test_post_reselects_only_when_the_host_may_run_another_route(self) -> None:
        session = self.session()
        self.hub._bind_dsh_session(session)
        self.host.calls.clear()
        self.hub._sync_dsh_model(session)
        self.assertEqual(self.host.calls, [], "same host, same route: nothing to do")

        session.provider = "qwen38-max"
        self.hub._sync_dsh_model(session)
        self.assertEqual(self.host.calls, [("session.selectModel", "desktop:demo:1", *self.QWEN)])

        self.host.calls.clear()
        session.provider = "deepseek-v4-flash"
        self.write_host_record(pid=202, started="2026-11-10T01:00:00Z")
        self.hub._sync_dsh_model(session)
        self.assertEqual([call[0] for call in self.host.calls], [
            "host.describe", "session.create", "session.selectModel", "session.cancel",
            "workspace.archiveSession", "session.selectModel",
        ])
        self.assertEqual(self.host.calls[-1], ("session.selectModel", "desktop:demo:1", *self.NATIVE))

    def test_post_moves_the_route_before_the_turn_and_reports_the_host_effort(self) -> None:
        session = self.session()
        self.hub._bind_dsh_session(session)
        self.host.calls.clear()
        self.hub.get = lambda session_id: session
        self.hub._turn_prompt = lambda state, goal: goal

        def post(state, goal, *, prompt):
            self.host.calls.append(("session.prompt", state.dsh_session_id))
            return {"session_id": state.session_id, "status": "running"}

        self.hub._post_dsh_message = post
        reply = self.hub.post_message(session.session_id, {"text": "x", "provider": "qwen38-max"})
        self.assertEqual(self.host.calls, [
            ("session.selectModel", "desktop:demo:1", *self.QWEN),
            ("session.prompt", "desktop:demo:1"),
        ])
        self.assertEqual((reply["provider"], reply["reasoning_effort"]), ("qwen38-max", None))

        self.host.calls.clear()
        self.write_host_record(pid=303, started="2026-11-10T02:00:00Z")
        reply = self.hub.post_message(session.session_id, {"text": "y", "provider": "deepseek-v4-flash"})
        self.assertEqual(self.host.calls[-2:], [
            ("session.selectModel", "desktop:demo:1", *self.NATIVE),
            ("session.prompt", "desktop:demo:1"),
        ])
        self.assertEqual(self.host.calls[0], ("host.describe",))
        self.assertEqual((reply["provider"], reply["reasoning_effort"]), ("deepseek-v4-flash", "high"))

    def test_restored_session_is_moved_off_the_logged_pi_ai_route(self) -> None:
        session = self.session(dsh_session_id="desktop:demo:1")
        self.host.default = ("deepseek-v4-flash", "deepseek-flash")
        self.hub._sync_dsh_model(session)
        self.assertEqual(self.host.calls[0], ("host.describe",))
        self.assertEqual(self.host.calls[-1], ("session.selectModel", "desktop:demo:1", *self.NATIVE))
        self.assertEqual(self.host.default, self.NATIVE)

    def test_scripted_sessions_never_touch_the_route(self) -> None:
        session = self.session(provider="scripted")
        self.hub._bind_dsh_session(session)
        self.hub._sync_dsh_model(session)
        self.assertEqual([call[0] for call in self.host.calls], ["session.create"])

    def test_concurrent_creates_each_stamp_their_own_route(self) -> None:
        host = RacingDshHost(self.root, ("bailian-deepseek", "deepseek-v4.1-flash"))
        self.hub._dsh_host = host
        sessions = {
            "a": self.session(session_id="desktop:demo:a"),
            "b": self.session("qwen38-max", session_id="desktop:demo:b"),
        }
        errors: list[BaseException] = []

        def bind(name: str) -> None:
            try:
                self.hub._bind_dsh_session(sessions[name])
            except BaseException as error:
                errors.append(error)

        first = threading.Thread(target=bind, args=("a",))
        first.start()
        self.assertTrue(host.a_moved.wait(5))
        second = threading.Thread(target=bind, args=("b",))
        second.start()
        first.join(5)
        second.join(5)
        self.assertEqual(errors, [])
        stamped = {
            call[1]: call[2] for call in host.calls
            if call[0] == "session.create" and not call[1].startswith("carrier-")
        }
        self.assertEqual(stamped, {
            "desktop:demo:a": "default=deepseek-v4-flash/deepseek-flash",
            "desktop:demo:b": "default=qwen38-max/qwen3.8-max",
        })


class RacingDshHost(FakeDshHost):
    """Holds A's carrier just after it moved the default, until B's carrier has moved it too."""

    def __init__(self, runtime_dir: Path, default: tuple[str, str]) -> None:
        super().__init__(runtime_dir, default)
        self.a_moved = threading.Event()
        self.b_moved = threading.Event()

    def session_select_model(self, session_id, provider, model, *, reasoning_effort=None) -> dict:
        value = super().session_select_model(session_id, provider, model, reasoning_effort=reasoning_effort)
        if session_id.startswith("carrier-"):
            if provider == "deepseek-v4-flash":
                self.a_moved.set()
                # Serialised creates never get here while A is inside; 0.3 s is the give-up.
                self.b_moved.wait(0.3)
            else:
                self.b_moved.set()
        return value


class TurnNumberingTests(unittest.TestCase):
    def test_turns_after_a_bridge_restart_continue_the_saved_count(self) -> None:
        from cdm_ir.vnext.desktop_bridge.sessions import SessionHub

        rows = [{"session_id": "desktop:demo:1", "project_id": "demo", "title": "柱子截面", "turn_count": 3}]
        with tempfile.TemporaryDirectory(prefix="cdm-ir-turns-") as tmp:
            root = Path(tmp)
            (root / "demo" / "sessions").mkdir(parents=True)
            hub = SimpleNamespace(
                projects_root=root,
                _read_index_rows=lambda project_id: rows,
                _default_region=lambda project_id, drawing_id: None,
                runtime=lambda project_id: SimpleNamespace(
                    layout=SimpleNamespace(root=root), project_ref="project:demo",
                ),
                _turns_from_events=SessionHub._turns_from_events,
                dsh_host=lambda: SimpleNamespace(session_prompt=lambda session_id, text, mode: None),
                _arm_timeout=lambda session: None,
                _disarm_timeout=lambda session: None,
            )
            hub._upsert_index = lambda session: rows[0].update(
                turn_count=SessionHub._summary(hub, session)["turn_count"],
            )
            for question, turn_id in (("第四问", "turn-4"), ("第五问", "turn-5")):
                with self.subTest(turn_id=turn_id):
                    restarted = SessionHub._hydrate(hub, "desktop:demo:1")
                    self.assertEqual(SessionHub._post_dsh_message(hub, restarted, question)["turn_id"], turn_id)
        self.assertEqual(rows[0]["turn_count"], 5)


class PlanReparseTests(unittest.TestCase):
    def test_entries_parsed_by_an_older_parser_are_listed(self) -> None:
        from cdm_ir.plan.chapter_tree import PLAN_PARSE_VERSION
        from cdm_ir.vnext.runtime import ProjectRuntime

        def doc(key: str, revision: int, entry: str, version) -> SimpleNamespace:
            value = {"inbox_entry_id": entry}
            if version is not None:
                value["parse_version"] = version
            return SimpleNamespace(fact_kind="plan_doc", stable_key=key, revision=revision, value=value)

        records = [
            doc("ground.plan-doc:a", 1, "inbox:reference:a", None),
            doc("ground.plan-doc:a", 2, "inbox:reference:a", PLAN_PARSE_VERSION),
            doc("ground.plan-doc:b", 1, "inbox:reference:b", PLAN_PARSE_VERSION - 1),
            SimpleNamespace(fact_kind="plan_section", stable_key="s", revision=1, value={}),
        ]
        fake = SimpleNamespace(ground=SimpleNamespace(iter_records=lambda: iter(records)))
        self.assertEqual(ProjectRuntime.plan_entries_needing_reparse(fake), ["inbox:reference:b"])

    def test_reintake_runs_once_per_project_in_the_background(self) -> None:
        from cdm_ir.harness.contracts import StopReason
        from cdm_ir.vnext.desktop_bridge.sessions import SessionHub
        from cdm_ir.vnext.inbox import read_plan_intake_statuses

        with tempfile.TemporaryDirectory(prefix="cdm-ir-reparse-") as tmp:
            intakes: list[str] = []
            finished = threading.Event()
            known = {"inbox:reference:stale", "inbox:reference:broken"}

            def run_plan_intake(*, inbox_entry_id: str):
                intakes.append(inbox_entry_id)
                if inbox_entry_id == "inbox:reference:broken":
                    finished.set()
                    raise RuntimeError("parser exploded")
                return SimpleNamespace(stop_reason=StopReason.COMPLETED)

            runtime = SimpleNamespace(
                layout=SimpleNamespace(plan_intake_status=Path(tmp) / "plan-intake-status.jsonl"),
                plan_entries_needing_reparse=lambda: [
                    "inbox:reference:stale", "inbox:reference:gone", "inbox:reference:broken",
                ],
                plan_inbox=lambda: SimpleNamespace(
                    get_document=lambda entry_id: object() if entry_id in known else None,
                ),
                run_plan_intake=run_plan_intake,
            )
            hub = SimpleNamespace(_lock=threading.Lock(), _plan_reparse_projects=set())
            hub._plan_reparse_safe = lambda *args: SessionHub._plan_reparse_safe(hub, *args)
            with self.assertLogs("cdm_ir.vnext.desktop_bridge.sessions", level="WARNING") as logs:
                SessionHub._schedule_plan_reparse(hub, "demo", runtime)
                self.assertTrue(finished.wait(5))
                for thread in threading.enumerate():
                    if thread.name == "plan-reparse-demo":
                        thread.join(5)
            self.assertIn("inbox:reference:broken", "\n".join(logs.output))
            SessionHub._schedule_plan_reparse(hub, "demo", runtime)
            statuses = read_plan_intake_statuses(runtime.layout)
        self.assertEqual(intakes, ["inbox:reference:stale", "inbox:reference:broken"])
        self.assertEqual(statuses["inbox:reference:stale"]["status"], "completed")
        self.assertEqual(statuses["inbox:reference:broken"]["status"], "failed")
        self.assertNotIn("inbox:reference:gone", statuses)


class SessionTitleTests(unittest.TestCase):
    PLAN_LINE = (
        "（当前方案库 共 1 份：inbox_entry_id=inbox:reference:4f2a "
        "title=混凝土工程施工方案 original_name=混凝土方案.docx）"
    )
    PICK_GOAL = "（当前点选 handle=6B8DC drawing_id=6D8D4 kind=text bbox=1,2,3,4）\n这个对象是什么？"

    def test_strip_matches_the_renderer_split(self) -> None:
        from cdm_ir.vnext.desktop_bridge.pick_context import strip_injected_context

        # Same cases as desktop/renderer/src/chat-dsh/injectedContext.test.mjs.
        cases = {
            f"{self.PLAN_LINE}\n帮我审查这份方案": "帮我审查这份方案",
            "（当前方案库 共 1 份：inbox_entry_id=e1 title=筏板方案（修订版））\n审查一下": "审查一下",
            "（当前点选 handle=6B8DC drawing_id=6D8D4 kind=text bbox=1,2,3,4 point=2,3）\n这个对象是什么？\n第二行":
                "这个对象是什么？\n第二行",
            "（当前框选 drawing_id=6D8D4 bbox=0,0,10,10）\r\n这些构件的截面": "这些构件的截面",
            "（当前未选中任何对象：画布上没有 active_object，drawing_id=6D8D4）\n这个是什么": "这个是什么",
            "（当前点选 handle=1）\n（当前点选 handle=1）\n这个": "这个",
            "普通问题": "普通问题",
            "请解释（当前点选）是什么": "请解释（当前点选）是什么",
            self.PLAN_LINE: self.PLAN_LINE,
            "": "",
            "（当前框选的这些构件）\n请统计数量": "（当前框选的这些构件）\n请统计数量",
            "（当前点选的柱子）\n是什么截面？": "（当前点选的柱子）\n是什么截面？",
            "（当前方案库里有几份）\n列一下": "（当前方案库里有几份）\n列一下",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(strip_injected_context(text), expected)

    def test_title_fallback_matches_the_renderer(self) -> None:
        from cdm_ir.vnext.desktop_bridge.pick_context import title_without_injected_context

        # Same cases as titleWithoutInjectedContext in injectedContext.test.mjs.
        cases = {
            "（当前点选 handle=1 drawing_id=6D8D4）\n这个对象是什么？": "这个对象是什么？",
            "（当前点选 handle=6B8DC drawing_id=6D8D4）这个对象是什么": "这个对象是什么",
            "（当前点选 handle=1）这个（选中的）": "这个（选中的）",
            "（当前方案库 共 1 份：inbox_entry_id=e1 title=筏板方案（修订版））审查一下": "审查一下",
            "（当前方案库 共 1 份：title=甲）（当前框选 bbox=0,0,1,1）这些构件": "这些构件",
            "（当前点选 handle=6B8DC drawing_id=6D8D4 kind=te": "点选对象提问",
            self.PLAN_LINE: "方案库相关提问",
            "（当前未选中任何对象：画布上没有 active_object，drawing_i": "未选中对象时的提问",
            "（当前框选 drawing_id=6D8D4 bbox=0,0,10,10）": "框选范围提问",
            "（当前点选的柱子）是什么截面？": "（当前点选的柱子）是什么截面？",
            "（当前框选的这些构件）请统计数量": "（当前框选的这些构件）请统计数量",
            "请解释（当前点选）是什么": "请解释（当前点选）是什么",
            "新对话": "新对话",
            "": "",
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(title_without_injected_context(title), expected)

    def test_old_stored_titles_are_rederived_on_load(self) -> None:
        from cdm_ir.vnext.desktop_bridge.sessions import TITLE_CHARS, SessionHub, _public_summary

        cut = self.PICK_GOAL.replace("\n", "")[:TITLE_CHARS]
        glued = "（当前点选 handle=1）这个对象是什么"
        rows = [
            {"session_id": f"desktop:demo:{name}", "project_id": "demo", "title": title, "first_message": title}
            for name, title in (("cut", cut), ("glued", glued), ("goal", cut), ("clean", "（当前点选的柱子）是什么截面？"))
        ]
        with tempfile.TemporaryDirectory(prefix="cdm-ir-titles-") as tmp:
            root = Path(tmp)
            (root / "demo" / "sessions").mkdir(parents=True)
            SessionEventStore(root / "demo" / "sessions" / "events.jsonl").append(
                session_id="desktop:demo:goal", turn_id="turn-1", step_id="header",
                event_type=EventType.REQUEST_HEADER,
                payload={"request_header": {"goal": self.PICK_GOAL, "scope": {}}},
            )
            hub = SimpleNamespace(
                projects_root=root,
                _read_index_rows=lambda project_id: rows,
                _default_region=lambda project_id, drawing_id: None,
                runtime=lambda project_id: SimpleNamespace(
                    layout=SimpleNamespace(root=root), project_ref="project:demo",
                ),
                _turns_from_events=SessionHub._turns_from_events,
            )
            expected = {
                "cut": "点选对象提问",
                "glued": "这个对象是什么",
                "goal": "这个对象是什么？",
                "clean": "（当前点选的柱子）是什么截面？",
            }
            for name, title in expected.items():
                with self.subTest(name=name):
                    session = SessionHub._hydrate(hub, f"desktop:demo:{name}")
                    self.assertEqual((session.title, session.first_message), (title, title))
        listed = {row["session_id"]: _public_summary(row) for row in rows}
        self.assertEqual(listed["desktop:demo:cut"]["title"], "点选对象提问")
        self.assertEqual(listed["desktop:demo:glued"]["first_message"], "这个对象是什么")
        self.assertEqual(listed["desktop:demo:clean"]["title"], "（当前点选的柱子）是什么截面？")

    def test_every_composed_line_is_stripped(self) -> None:
        from cdm_ir.vnext.desktop_bridge.pick_context import strip_injected_context, with_pick_context

        composed = [
            with_pick_context("这个对象是什么", {"handle": "6B8DC", "drawing_id": "6D8D4", "bbox": [1, 2, 3, 4]}),
            with_pick_context("这些构件的截面", None, region={"xmin": 0, "ymin": 0, "xmax": 10, "ymax": 10},
                              drawing_id="6D8D4"),
            with_pick_context("这个是什么", None, drawing_id="6D8D4", state_empty=True),
            with_pick_context("这个方案的立杆间距", None,
                              plan_documents=[{"inbox_entry_id": "e1", "title": "筏板方案（修订版）"}]),
        ]
        for text, typed in zip(composed, ("这个对象是什么", "这些构件的截面", "这个是什么", "这个方案的立杆间距")):
            with self.subTest(typed=typed):
                self.assertNotEqual(text, typed)
                self.assertEqual(strip_injected_context(text), typed)

    def test_titles_come_from_what_the_user_typed(self) -> None:
        from cdm_ir.vnext.desktop_bridge.sessions import SessionHub, SessionState, clip_title

        self.assertEqual(clip_title(self.PICK_GOAL), "这个对象是什么？")
        self.assertEqual(clip_title(f"{self.PLAN_LINE}\n帮我审查\n这份方案"), "帮我审查这份方案")
        self.assertEqual(clip_title(self.PLAN_LINE), "方案库相关提问")

        prompts: list[str] = []
        hub = SimpleNamespace(
            _upsert_index=lambda session: None,
            dsh_host=lambda: SimpleNamespace(
                session_prompt=lambda session_id, text, mode: prompts.append(text),
            ),
            _arm_timeout=lambda session: None,
            _disarm_timeout=lambda session: None,
        )
        session = SessionState(
            session_id="desktop:demo:1", project_id="demo", drawing_id="6D8D4", region_id=None,
            sheet_ref=None, disciplines=[], skill_ids=(), allowed_object_types=(),
            provider="scripted", runtime_root=Path(tempfile.gettempdir()), project_ref="project:demo",
        )
        SessionHub._post_dsh_message(hub, session, self.PICK_GOAL)
        self.assertEqual((session.title, session.first_message), ("这个对象是什么？", "这个对象是什么？"))
        self.assertEqual(prompts, [self.PICK_GOAL], "the model still receives the context line")

        rows = [{
            "session_id": "desktop:demo:2",
            "event_type": "request_header",
            "timestamp": "2026-11-10T00:00:00+00:00",
            "payload": {"request_header": {"goal": self.PICK_GOAL, "scope": {}}},
        }]
        summary = SessionHub._summary_from_event_rows(
            SimpleNamespace(_default_region=lambda project_id, drawing_id: None),
            "desktop:demo:2", rows, "demo",
        )
        self.assertEqual((summary["title"], summary["first_message"]), ("这个对象是什么？", "这个对象是什么？"))


if __name__ == "__main__":
    unittest.main()
