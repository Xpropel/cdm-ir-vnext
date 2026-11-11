"""Ground append path and incremental index (unittest, temp dirs only).

Covers the append-policy cache in AppendOnlyJsonlStore (duplicate ids, revision
rules, other writers invalidating it), the unchanged append_many contract, the
append budget on a large stream, batched plan intake, update_ground_index
against a full rebuild, and the per-project Ground lock.

Run::
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from docx import Document

from cdm_ir.capabilities.catalog import _catalog_specs
from cdm_ir.capabilities.ground_writer import CapabilityGroundWriter
from cdm_ir.capabilities.plan_tools import make_plan_intake_executor
from cdm_ir.ground import DeterministicDerivation, GroundFact, GroundStore
from cdm_ir.ground.index import GroundIndex, build_ground_index, indexed_ground_bytes, update_ground_index
from cdm_ir.kernel import RecordOrigin, RecordScope
from cdm_ir.plan.inbox import InboxDocument, MemoryPlanInbox

REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECT_REF = "project:perf"
SCOPE = RecordScope(project_ref=PROJECT_REF)
DUMP_QUERIES = {
    "facts": "SELECT * FROM facts ORDER BY fact_rowid",
    "relations": "SELECT * FROM relations ORDER BY 1, 2, 3",
    "fact_bounds": "SELECT * FROM fact_bounds ORDER BY fact_rowid",
    "fact_search": "SELECT rowid, record_id, search_text FROM fact_search ORDER BY rowid",
    "metadata": "SELECT key, value FROM metadata ORDER BY key",
    "resources": "SELECT * FROM resources ORDER BY resource_id",
}
# Three sections share one chapter path, as in real plans with unnumbered headings.
REPEATED_HEADINGS = (
    ("一、工程概况", "框架柱混凝土强度等级C40，坍落度控制在180mm。"),
    ("一、工程概况", "基础筏板属大体积混凝土，筏板混凝土强度等级C35，抗渗等级P6。"),
    ("一、工程概况", "混凝土浇筑后12h内覆盖养护，养护时间不少于14天。"),
    ("二、编制依据", "混凝土结构工程施工质量验收规范。"),
)


def fact(
    name: str,
    *,
    revision: int = 1,
    supersedes: tuple[str, ...] = (),
    text: str = "",
    value: object = None,
) -> GroundFact:
    return GroundFact(
        stable_key=f"ground.test:{name}",
        scope=SCOPE,
        fact_kind="plan_param",
        value=value if value is not None else {"text": text or f"{name} 混凝土强度等级C35"},
        producer="plan.intake",
        producer_version="1.0.0",
        source_revision_hash="sha:test",
        origin=RecordOrigin.DETERMINISTIC,
        revision=revision,
        supersedes_refs=supersedes,
    )


def ref(item: GroundFact) -> str:
    return str(item.to_record()["record_id"])


def stream_lines(path: Path) -> list[bytes]:
    return [line for line in path.read_bytes().split(b"\n") if line.strip()]


def stream_ids(path: Path) -> list[str]:
    return [json.loads(line)["record_id"] for line in stream_lines(path)]


def plan_docx(sections: tuple[tuple[str, str], ...]) -> bytes:
    document = Document()
    document.add_heading("混凝土工程施工方案", 0)
    for heading, paragraph in sections:
        document.add_heading(heading, 1)
        document.add_paragraph(paragraph)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def plan_document(data: bytes, entry_id: str = "inbox:reference:00000000000000aa") -> InboxDocument:
    return InboxDocument(
        entry_id=entry_id,
        stored_name="file.docx",
        title="混凝土工程施工方案",
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        sha256=hashlib.sha256(data).hexdigest(),
        bytes=len(data),
        original_name="混凝土工程施工方案.docx",
        suffix=".docx",
        data=data,
        received_at="2026-11-10T00:00:00+00:00",
    )


class StoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-ground-append-")
        self.root = Path(self._tmp.name)
        self.path = self.root / "ground" / "facts.jsonl"

    def tearDown(self) -> None:
        self._tmp.cleanup()


class AppendPolicyCacheTests(StoreTestCase):
    def test_duplicate_record_id_rejected_with_warm_cache(self) -> None:
        store = GroundStore(self.path)
        store.append(fact("a"))
        store.append(fact("b"))
        with self.assertRaisesRegex(ValueError, "already contains 'ground.test:a@1'"):
            store.append(fact("a", text="different payload"))
        with self.assertRaisesRegex(ValueError, "already contains 'ground.test:b@1'"):
            store.append_many([fact("c"), fact("b", text="different payload")])
        self.assertEqual(store.append(fact("a"))["record_id"], "ground.test:a@1")
        self.assertEqual(stream_ids(self.path), ["ground.test:a@1", "ground.test:b@1"])

    def test_revision_rules_hold_with_warm_cache(self) -> None:
        store = GroundStore(self.path)
        first = fact("k")
        store.append(first)
        rejected = (
            (fact("k", revision=3, supersedes=(ref(first),), text="v3"),
             "monotonic and contiguous: expected 2"),
            (fact("k", revision=2, text="v2"), "supersede exactly the latest"),
            (fact("k", revision=2, supersedes=("ground.test:other@1",), text="v2"),
             "supersede exactly the latest"),
            (fact("new", revision=2, supersedes=(ref(first),)), "first stable-key revision must be 1"),
            (DeterministicDerivation(
                stable_key="ground.test:k", scope=SCOPE, operation="count", result=1,
                producer="compute.count", producer_version="1.0.0",
                input_refs=(ref(first),), revision=2, supersedes_refs=(ref(first),),
            ), "cannot change record_type"),
        )
        for candidate, message in rejected:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                store.append(candidate)
        second = fact("k", revision=2, supersedes=(ref(first),), text="v2")
        store.append(second)
        store.append(fact("k", revision=3, supersedes=(ref(second),), text="v3"))
        self.assertEqual(
            stream_ids(self.path), ["ground.test:k@1", "ground.test:k@2", "ground.test:k@3"],
        )

    def test_append_by_another_instance_invalidates_cache(self) -> None:
        mine, other = GroundStore(self.path), GroundStore(self.path)
        first = fact("k")
        mine.append(first)
        self.assertEqual(len(list(mine.iter_records())), 1)
        second = fact("k", revision=2, supersedes=(ref(first),), text="other instance")
        other.append(second)
        # A stale view would still see revision 1 as latest and accept a twin @2.
        with self.assertRaisesRegex(ValueError, "already contains 'ground.test:k@2'"):
            mine.append(fact("k", revision=2, supersedes=(ref(first),), text="stale twin"))
        mine.append(fact("k", revision=3, supersedes=(ref(second),), text="v3"))
        self.assertEqual([item.revision for item in mine.iter_records()], [1, 2, 3])
        self.assertEqual(mine.get_record("ground.test:k@2").value["text"], "other instance")

    def test_append_by_another_process_invalidates_cache(self) -> None:
        store = GroundStore(self.path)
        first = fact("k")
        store.append(first)
        script = textwrap.dedent("""
            import sys
            from cdm_ir.ground import GroundFact, GroundStore
            from cdm_ir.kernel import RecordOrigin, RecordScope
            GroundStore(sys.argv[1]).append(GroundFact(
                stable_key="ground.test:k", scope=RecordScope(project_ref="project:perf"),
                fact_kind="plan_param", value={"text": "other process"},
                producer="plan.intake", producer_version="1.0.0",
                source_revision_hash="sha:test", origin=RecordOrigin.DETERMINISTIC,
                revision=2, supersedes_refs=(sys.argv[2],),
            ))
        """)
        subprocess.run(
            [sys.executable, "-c", script, str(self.path), ref(first)],
            cwd=REPO_ROOT, check=True, capture_output=True, timeout=120,
        )
        with self.assertRaisesRegex(ValueError, "already contains 'ground.test:k@2'"):
            store.append(fact("k", revision=2, supersedes=(ref(first),), text="stale twin"))
        with self.assertRaisesRegex(ValueError, "expected 3"):
            store.append(fact("k", revision=4, supersedes=("ground.test:k@3",), text="gap"))
        store.append(fact("k", revision=3, supersedes=("ground.test:k@2",), text="v3"))
        self.assertEqual(len(stream_lines(self.path)), 3)

    def test_replaced_stream_invalidates_cache(self) -> None:
        store = GroundStore(self.path)
        store.append(fact("old"))
        replacement = self.path.with_name("replacement.jsonl")
        GroundStore(replacement).append(fact("new"))
        os.replace(replacement, self.path)
        store.append(fact("old"))
        with self.assertRaisesRegex(ValueError, "already contains 'ground.test:new@1'"):
            store.append(fact("new", text="different payload"))
        self.assertEqual(stream_ids(self.path), ["ground.test:new@1", "ground.test:old@1"])

    def test_concurrent_threads_keep_the_policy(self) -> None:
        shared = GroundStore(self.path)
        errors: list[BaseException] = []

        def fill(worker: int) -> None:
            store = shared if worker % 2 else GroundStore(self.path)
            try:
                for index in range(25):
                    store.append(fact(f"w{worker}-{index}"))
            except BaseException as error:  # noqa: BLE001 — surfaced by the assertion below
                errors.append(error)

        outcomes: list[str] = []

        def race(worker: int) -> None:
            store = shared if worker % 2 else GroundStore(self.path)
            try:
                store.append(fact("contested", text=f"writer {worker}"))
                outcomes.append("ok")
            except ValueError as error:
                outcomes.append(str(error))

        for target in (fill, race):
            threads = [threading.Thread(target=target, args=(worker,)) for worker in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(outcomes.count("ok"), 1, outcomes)
        self.assertTrue(all(
            "already contains 'ground.test:contested@1'" in item
            for item in outcomes if item != "ok"
        ))
        record_ids = stream_ids(self.path)
        self.assertEqual(len(record_ids), 201)
        self.assertEqual(len(set(record_ids)), 201)

    def test_unicode_line_separators_do_not_break_later_appends(self) -> None:
        store = GroundStore(self.path)
        store.append(fact("separators", text="第一行\u2028第二行\u0085第三行\u2029"))
        GroundStore(self.path).append(fact("cold-cache"))
        store.append(fact("warm-cache"))
        self.assertEqual(len(list(GroundStore(self.path).iter_records())), 3)


class AppendManyContractTests(StoreTestCase):
    def test_rejected_batch_writes_nothing(self) -> None:
        store = GroundStore(self.path)
        store.append(fact("seed"))
        before = self.path.read_bytes()
        with self.assertRaisesRegex(
            ValueError, "^the first stable-key revision must be 1 without supersedes$",
        ):
            store.append_many([fact("x"), fact("y"), fact("z", revision=2)])
        self.assertEqual(self.path.read_bytes(), before)
        store.append_many([fact("x"), fact("y")])
        self.assertEqual(
            stream_ids(self.path), ["ground.test:seed@1", "ground.test:x@1", "ground.test:y@1"],
        )

    def test_batch_chains_revisions_in_request_order(self) -> None:
        store = GroundStore(self.path)
        first = fact("k")
        second = fact("k", revision=2, supersedes=(ref(first),), text="v2")
        third = fact("k", revision=3, supersedes=(ref(second),), text="v3")
        records = store.append_many([first, second, third])
        expected = ["ground.test:k@1", "ground.test:k@2", "ground.test:k@3"]
        self.assertEqual([record["record_id"] for record in records], expected)
        self.assertEqual(stream_ids(self.path), expected)

    def test_batch_error_messages_are_unchanged(self) -> None:
        store = GroundStore(self.path)
        first = fact("k")
        store.append(first)
        rejected = (
            ([fact("k", revision=3, supersedes=(ref(first),))],
             "^revision must be monotonic and contiguous$"),
            ([fact("k", revision=2)], "^a new revision must supersede exactly the latest revision$"),
            ([fact("n"), fact("n", text="twin")],
             "^append-only store already contains 'ground.test:n@1'$"),
            ([fact("k")], "^append-only store already contains 'ground.test:k@1'$"),
        )
        for batch, message in rejected:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                store.append_many(batch)
        self.assertEqual(stream_ids(self.path), ["ground.test:k@1"])

    def test_empty_batch_touches_nothing(self) -> None:
        self.assertEqual(GroundStore(self.path).append_many([]), ())
        self.assertFalse(self.path.exists())


class AppendThroughputTests(StoreTestCase):
    def test_200_appends_to_a_2000_record_20kb_stream_take_under_5s(self) -> None:
        filler = "KZ1 柱混凝土强度等级C35，坍落度180mm。" * 400
        self.path.parent.mkdir(parents=True)
        with self.path.open("wb") as stream:
            for index in range(2000):
                record = fact(f"bulk-{index}", value={"text": filler, "index": index}).to_record()
                line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
                stream.write(line.encode("utf-8"))
        self.assertGreater(self.path.stat().st_size, 2000 * 20_000)
        store = GroundStore(self.path)
        started = time.perf_counter()
        for index in range(200):
            store.append(fact(f"new-{index}"))
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 5.0, f"200 appends took {elapsed:.2f}s")
        self.assertEqual(len(stream_lines(self.path)), 2200)


class PlanIntakeBatchTests(StoreTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.store = GroundStore(self.path)
        self.spec = next(
            spec for spec, _disposition, _enabled in _catalog_specs()
            if spec.capability_id == "plan.intake"
        )

    def intake(self, document: InboxDocument) -> tuple[dict, mock.Mock, mock.Mock]:
        writer = CapabilityGroundWriter(self.store, self.spec)
        context = SimpleNamespace(
            writer=writer, scope=SCOPE, session_ref="session:test",
            action=SimpleNamespace(action_id="action:test"),
        )
        executor = make_plan_intake_executor(MemoryPlanInbox([document]))
        with mock.patch.object(self.store, "append", wraps=self.store.append) as single, \
                mock.patch.object(self.store, "append_many", wraps=self.store.append_many) as batch:
            result = executor({"inbox_entry_id": document.entry_id}, context)
        return result, single, batch

    def test_one_append_per_document_with_dependencies_in_order(self) -> None:
        result, single, batch = self.intake(plan_document(plan_docx(REPEATED_HEADINGS)))
        self.assertEqual((single.call_count, batch.call_count), (0, 1))
        records = [json.loads(line) for line in stream_lines(self.path)]
        self.assertEqual(result["data"]["written_count"], len(records))
        self.assertEqual(result["data"]["reused_count"], 0)
        kinds = [record["fact_kind"] for record in records]
        self.assertEqual(kinds[0], "plan_doc")
        self.assertEqual(kinds[-1], "plan_claim_coverage")
        position = {record["record_id"]: index for index, record in enumerate(records)}
        for index, record in enumerate(records):
            for dependency in record["input_refs"]:
                self.assertLess(position[dependency], index, record["record_id"])
        chains: dict[str, list[dict]] = {}
        for record in records:
            chains.setdefault(record["stable_key"], []).append(record)
        repeated = [chain for chain in chains.values() if len(chain) > 1]
        self.assertTrue(repeated)
        for chain in repeated:
            self.assertEqual([record["revision"] for record in chain], list(range(1, len(chain) + 1)))
            self.assertEqual(
                [record["supersedes_refs"] for record in chain],
                [[]] + [[record["record_id"]] for record in chain[:-1]],
            )

    def test_reintake_reuses_or_revises_in_one_batch(self) -> None:
        data = plan_docx(REPEATED_HEADINGS)
        self.intake(plan_document(data))
        written = len(stream_lines(self.path))
        same, _single, batch = self.intake(plan_document(data))
        self.assertEqual(batch.call_count, 0)
        self.assertEqual(same["data"]["written_count"], 0)
        self.assertEqual(len(stream_lines(self.path)), written)
        changed = plan_docx(REPEATED_HEADINGS + (("三、施工部署", "柱混凝土强度等级C45。"),))
        revised, single, batch = self.intake(plan_document(changed))
        self.assertEqual((single.call_count, batch.call_count), (0, 1))
        latest: dict[str, dict] = {}
        for item in self.store.iter_records():
            record = item.to_record()
            latest[record["stable_key"]] = record
        doc = next(record for record in latest.values() if record["fact_kind"] == "plan_doc")
        self.assertEqual(doc["revision"], 2)
        self.assertEqual(revised["data"]["written_count"], len(stream_lines(self.path)) - written)

    def test_fact_batch_assigns_final_refs_before_commit(self) -> None:
        writer = CapabilityGroundWriter(self.store, self.spec)
        common = {"scope": SCOPE, "source_revision_hash": "sha:1"}
        batch = writer.fact_batch()
        doc_ref, _ = batch.add(stable_key="ground.test:doc", fact_kind="plan_doc",
                               value={"title": "方案"}, **common)
        section = {"stable_key": "ground.test:sec", "fact_kind": "plan_section",
                   "value": {"path": "1"}, "input_refs": (doc_ref,), **common}
        first = batch.add(**section)
        self.assertEqual(batch.add(**section), (first[0], True))
        revised = batch.add(**{**section, "value": {"path": "1", "title": "二"}})
        self.assertEqual((doc_ref, first, revised), (
            "ground.test:doc@1", ("ground.test:sec@1", False), ("ground.test:sec@2", False),
        ))
        self.assertFalse(self.path.exists())
        batch.commit()
        self.assertEqual(
            stream_ids(self.path), ["ground.test:doc@1", "ground.test:sec@1", "ground.test:sec@2"],
        )
        self.assertEqual(writer.latest_fact("ground.test:sec").revision, 2)
        again = writer.fact_batch()
        self.assertEqual(
            again.add(stable_key="ground.test:doc", fact_kind="plan_doc",
                      value={"title": "方案"}, **common),
            ("ground.test:doc@1", True),
        )
        again.commit()
        self.assertEqual(len(stream_lines(self.path)), 3)


class IncrementalIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-ground-index-")
        self.root = Path(self._tmp.name)
        self.ground = self.root / "facts.jsonl"
        self.database = self.root / "index.sqlite"
        self.reference = self.root / "reference.sqlite"
        self.store = GroundStore(self.ground)
        self.first = [indexed_fact(index) for index in range(6)]
        self.store.append_many(self.first)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def append_more(self) -> int:
        later = [indexed_fact(10 + index, inputs=(ref(self.first[index]),)) for index in range(4)]
        self.store.append_many(later)
        self.store.append(indexed_fact(
            0, revision=2, supersedes=(ref(self.first[0]),), inputs=(ref(later[0]),),
        ))
        self.store.append(DeterministicDerivation(
            stable_key="ground.test:derived", scope=SCOPE, operation="count",
            result={"count": 4, "text": "派生 KZ10"}, producer="compute.count",
            producer_version="1.0.0", input_refs=tuple(ref(item) for item in later),
        ))
        return 6

    def test_incremental_update_equals_full_rebuild(self) -> None:
        build_ground_index(self.ground, self.database)
        appended = self.append_more()
        summary = update_ground_index(self.ground, self.database)
        self.assertEqual((summary["mode"], summary["indexed_facts"]), ("incremental", appended))
        full = build_ground_index(self.ground, self.reference)
        self.assertEqual({key: summary[key] for key in full}, full)
        self.assertEqual(dump(self.database), dump(self.reference))
        self.assertEqual(query_results(self.database), query_results(self.reference))
        self.assertEqual(len(GroundIndex(self.database).query(limit=1000)), 6 + appended)

    def test_update_without_new_facts_is_a_no_op(self) -> None:
        build_ground_index(self.ground, self.database)
        before = dump(self.database)
        summary = update_ground_index(self.ground, self.database)
        self.assertEqual((summary["mode"], summary["indexed_facts"], summary["facts"]), ("current", 0, 6))
        self.assertEqual(dump(self.database), before)

    def test_indexed_bytes_are_the_covered_stream_length(self) -> None:
        self.assertIsNone(indexed_ground_bytes(self.database))
        self.assertFalse(self.database.exists())
        build_ground_index(self.ground, self.database)
        self.assertEqual(indexed_ground_bytes(self.database), self.ground.stat().st_size)
        self.append_more()
        self.assertLess(indexed_ground_bytes(self.database), self.ground.stat().st_size)
        update_ground_index(self.ground, self.database)
        self.assertEqual(indexed_ground_bytes(self.database), self.ground.stat().st_size)
        self.database.write_bytes(b"not a sqlite database" * 64)
        self.assertIsNone(indexed_ground_bytes(self.database))

    def test_unsafe_increments_rebuild_only_when_allowed(self) -> None:
        def execute(sql: str) -> None:
            with closing(sqlite3.connect(self.database)) as connection, connection:
                connection.execute(sql)

        def rewrite_stream() -> None:
            replacement = self.ground.with_name("rewritten.jsonl")
            GroundStore(replacement).append_many([indexed_fact(100 + index) for index in range(12)])
            os.replace(replacement, self.ground)

        damages = {
            "missing index": lambda: self.database.unlink(),
            "index without high-water mark": lambda: execute(
                "DELETE FROM metadata WHERE key LIKE 'ground_indexed_%'"
            ),
            "schema version changed": lambda: execute(
                "UPDATE metadata SET value = '1.0.0' WHERE key = 'schema_version'"
            ),
            "corrupt index": lambda: self.database.write_bytes(b"not a sqlite database" * 64),
            "stream rewritten": rewrite_stream,
            "stream truncated": lambda: self.ground.write_bytes(
                b"\n".join(stream_lines(self.ground)[:3]) + b"\n"
            ),
        }
        original = self.ground.read_bytes()
        for name, damage in damages.items():
            with self.subTest(name):
                self.ground.write_bytes(original)
                build_ground_index(self.ground, self.database)
                damage()
                left = self.database.read_bytes() if self.database.is_file() else None
                held = update_ground_index(self.ground, self.database, rebuild=False)
                self.assertEqual(held["mode"], "rebuild_required")
                self.assertEqual(self.database.read_bytes() if self.database.is_file() else None, left)
                summary = update_ground_index(self.ground, self.database)
                self.assertEqual(summary["mode"], "full")
                build_ground_index(self.ground, self.reference)
                self.assertEqual(dump(self.database), dump(self.reference))

    def test_failed_increment_leaves_the_index_unchanged(self) -> None:
        build_ground_index(self.ground, self.database)
        before = dump(self.database)
        valid = indexed_fact(50).to_record()
        tampered = indexed_fact(51).to_record()
        tampered["content_hash"] = "sha256:" + "0" * 64
        with self.ground.open("ab") as stream:
            for record in (valid, tampered):
                stream.write(json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n")
        with self.assertRaisesRegex(ValueError, "content_hash"):
            update_ground_index(self.ground, self.database)
        self.assertEqual(dump(self.database), before)
        self.assertIsNone(GroundIndex(self.database).get(valid["record_id"]))


class GroundLockTests(unittest.TestCase):
    def setUp(self) -> None:
        from cdm_ir.vnext.runtime import ProjectRuntime

        self._tmp = tempfile.TemporaryDirectory(prefix="cdm-ir-ground-lock-")
        self.root = Path(self._tmp.name)
        self.runtime = ProjectRuntime.initialize(self.root / "project", PROJECT_REF)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def other_thread_can_take_lock(self) -> bool:
        taken: list[bool] = []

        def attempt() -> None:
            lock = self.runtime.ground_lock()
            acquired = lock.acquire(blocking=False)
            if acquired:
                lock.release()
            taken.append(acquired)

        thread = threading.Thread(target=attempt)
        thread.start()
        thread.join()
        return taken[0]

    def test_runtimes_of_one_project_share_the_lock(self) -> None:
        from cdm_ir.vnext.runtime import ProjectRuntime

        reopened = ProjectRuntime.open(self.runtime.layout.root)
        self.assertIs(reopened.ground_lock(), self.runtime.ground_lock())
        other = ProjectRuntime.initialize(self.root / "other", "project:other")
        self.assertIsNot(other.ground_lock(), self.runtime.ground_lock())

    def test_ground_writing_playbooks_run_under_the_lock(self) -> None:
        from cdm_ir.vnext.runtime import ProjectRuntime

        held: dict[str, bool] = {}

        def probe(runtime, header, playbook_id, *, search_text=None):  # noqa: ANN001
            held[playbook_id] = not self.other_thread_can_take_lock()

        with mock.patch.object(ProjectRuntime, "_run_playbook", new=probe):
            for playbook_id in ("plan_intake", "intake_pipeline", "axis_grid_pipeline"):
                self.runtime.run_playbook(None, playbook_id)
        self.assertEqual(
            held, {"plan_intake": True, "intake_pipeline": True, "axis_grid_pipeline": False},
        )
        self.assertTrue(self.other_thread_can_take_lock())

    def test_refresh_indexes_only_appended_facts(self) -> None:
        self.runtime.ground.append_many([fact(f"r{index}") for index in range(3)])
        self.assertEqual(self.runtime.refresh_ground_index()["mode"], "full")
        self.runtime.ground.append(fact("r3"))
        summary = self.runtime.refresh_ground_index()
        self.assertEqual(
            (summary["mode"], summary["indexed_facts"], summary["facts"]), ("incremental", 1, 4),
        )
        self.assertIsNotNone(self.runtime.ground_index().get("ground.test:r3@1"))
        self.assertEqual(self.runtime.refresh_ground_index()["mode"], "current")

    def test_plan_intake_refreshes_the_index_incrementally(self) -> None:
        from cdm_ir.harness.contracts import StopReason
        from cdm_ir.vnext.inbox import register_inbox_bytes

        layout = self.runtime.layout
        first = register_inbox_bytes(
            layout, plan_docx(REPEATED_HEADINGS), filename="方案一.docx", kind="reference",
        )
        result = self.runtime.run_plan_intake(inbox_entry_id=first["entry_id"])
        self.assertIs(result.stop_reason, StopReason.COMPLETED)
        second = register_inbox_bytes(
            layout, plan_docx(REPEATED_HEADINGS[1:]), filename="方案二.docx", kind="reference",
        )
        with mock.patch(
            "cdm_ir.ground.index.sqlite_index._rebuild",
            side_effect=AssertionError("plan intake rebuilt the whole index"),
        ):
            result = self.runtime.run_plan_intake(inbox_entry_id=second["entry_id"])
        self.assertIs(result.stop_reason, StopReason.COMPLETED)
        self.assertEqual(update_ground_index(layout.ground, layout.ground_index)["mode"], "current")
        docs = GroundIndex(layout.ground_index).query(fact_kinds=("plan_doc",), limit=10)
        self.assertEqual(len(docs), 2)


def indexed_fact(
    index: int,
    *,
    revision: int = 1,
    supersedes: tuple[str, ...] = (),
    inputs: tuple[str, ...] = (),
) -> GroundFact:
    return GroundFact(
        stable_key=f"ground.test:idx-{index}",
        scope=RecordScope(
            project_ref=PROJECT_REF, drawing_ref=f"drawing:{index % 2}", discipline="structure",
        ),
        fact_kind="plan_section" if index % 3 else "dimension_text",
        value={
            "namespace": "ground",
            "payload": {
                "text": f"KZ{index} 混凝土强度等级C{30 + index}",
                "bbox": [index, index, index + 5, index + 2],
            },
        },
        producer="plan.intake",
        producer_version="1.0.0",
        source_revision_hash=f"sha:{revision}",
        origin=RecordOrigin.DETERMINISTIC,
        revision=revision,
        supersedes_refs=supersedes,
        input_refs=inputs,
    )


def dump(database: Path) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(database)) as connection:
        return {name: connection.execute(sql).fetchall() for name, sql in DUMP_QUERIES.items()}


def query_results(database: Path) -> dict[str, object]:
    index = GroundIndex(database)
    record_ids = [row["record_id"] for row in index.query(limit=1000)]
    return {
        "query": index.query(limit=1000),
        "by_kind": index.query(fact_kinds=("plan_section",), drawing_ref="drawing:1", limit=1000),
        "search": index.search("混凝土", limit=100),
        "search_mark": index.search("KZ10", limit=100),
        "bbox": index.in_bbox([0, 0, 12, 12], limit=100),
        "neighbors": [index.neighbors(record_id, limit=100) for record_id in record_ids],
        "records": index.get_many(record_ids),
        "relevant": index.retrieve_relevant("KZ 混凝土强度等级", limit=20),
    }


if __name__ == "__main__":
    unittest.main()
