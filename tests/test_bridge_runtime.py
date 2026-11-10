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

        self.assertEqual(DEFAULT_SESSION_TIMEOUT, 600)
        self.assertLessEqual(DEFAULT_SESSION_TIMEOUT, TIMEOUT_MAX)
        intake = next(spec for spec, _d, _e in _catalog_specs() if spec.capability_id == "plan.intake")
        self.assertEqual(intake.timeout_seconds, 300)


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
