"""``ui.show_sheet`` and ``ui.catalog.sheets`` check the project digest against Ground on every
call (``BridgeDisplayPort.get_digest``); the Ground hash behind the check is kept while
``facts.jsonl`` keeps its size, mtime and inode, and read on as the stream grows
(``digest.ground_intake_hash``). Hash computations and bytes parsed are counted, never timed."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cdm_ir.ground.models import GroundFact
from cdm_ir.ground.store import GroundStore
from cdm_ir.kernel import RecordScope
from cdm_ir.kernel.contracts import RecordOrigin, revision_id
from cdm_ir.vnext import digest
from cdm_ir.vnext.desktop_bridge.display import DisplayHub
from cdm_ir.vnext.runtime import ProjectRuntime


PROJECT_ID = "display-digest"
PROJECT = f"project:{PROJECT_ID}"


def fact(name: str, kind: str, value: dict, *, revision: int = 1) -> GroundFact:
    key = f"ground.display-digest:{name}"
    return GroundFact(
        stable_key=key, revision=revision, supersedes_refs=(revision_id(key, revision - 1),) if revision > 1 else (),
        scope=RecordScope(project_ref=PROJECT, drawing_ref="drawing:84194"),
        fact_kind=kind, value=value, producer="intake.test", producer_version="1.0.0",
        source_revision_hash=f"sha:{name}:{revision}", origin=RecordOrigin.DETERMINISTIC,
    )


class DigestCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="display-digest-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.runtime = ProjectRuntime.initialize(root / "projects" / PROJECT_ID, PROJECT)
        self.addCleanup(self.runtime.close)
        self.append("catalog", "sheet_catalog", {"drawing_id": "84194", "title": "一层结构平面图"})
        self.runtime.rebuild_digest()
        self.port = DisplayHub(
            outputs_dir=root / "outputs", cache_root=root / "cache", projects_root=root / "projects",
        ).port()
        self.hashes: list[object] = []
        real = digest.ground_intake_hash

        def counted(path):
            self.hashes.append(path)
            return real(path)

        patcher = mock.patch.object(digest, "ground_intake_hash", counted)
        patcher.start()
        self.addCleanup(patcher.stop)

    def append(self, name: str, kind: str, value: dict) -> None:
        self.runtime.ground.append(fact(name, kind, value))

    def test_repeated_calls_hash_ground_once_and_each_gets_its_own_payload(self) -> None:
        first = self.port.get_digest(PROJECT_ID)
        second = self.port.get_digest(PROJECT_ID)
        self.assertEqual([row["drawing_id"] for row in first["sheets"]], ["84194"])
        self.assertEqual(first, second)
        self.assertIsNot(first["sheets"], second["sheets"])
        rows = self.port.list_sheet_rows(PROJECT_ID)
        self.assertEqual([row["drawing_id"] for row in rows], ["84194"])
        self.assertEqual(len(self.hashes), 1)

    def test_a_ground_write_is_checked_on_the_next_call(self) -> None:
        self.assertIsNotNone(self.port.get_digest(PROJECT_ID))
        self.append("title", "title_block", {"drawing_id": "84194", "title": "一层结构平面图", "scale": "1:100"})
        self.assertIsNone(self.port.get_digest(PROJECT_ID))
        self.assertEqual(len(self.hashes), 2)
        self.runtime.rebuild_digest()
        refreshed = self.port.get_digest(PROJECT_ID)
        self.assertEqual([row["scale"] for row in refreshed["title_blocks"]], ["1:100"])
        self.assertEqual(len(self.hashes), 2)


class IntakeHashTests(unittest.TestCase):
    def test_read_on_as_the_stream_grows_equal_to_a_full_pass(self) -> None:
        with tempfile.TemporaryDirectory(prefix="intake-hash-") as tmp:
            path = Path(tmp) / "facts.jsonl"
            store = GroundStore(path)
            store.append(fact("catalog", "sheet_catalog", {"drawing_id": "84194"}))
            store.append(fact("other", "structure_extraction_candidate", {"x": 1}))
            hashes = digest.GroundIntakeHashes()
            self.assertEqual(hashes(path), digest.digest_source_hash(GroundStore(path)))
            read = hashes.parsed_bytes
            self.assertEqual(read, path.stat().st_size)
            for record in (fact("catalog", "sheet_catalog", {"drawing_id": "84194", "title": "新"}, revision=2),
                           fact("title", "title_block", {"drawing_id": "84194"}),
                           fact("other", "structure_extraction_candidate", {"x": 2}, revision=2)):
                size = path.stat().st_size
                store.append(record)
                self.assertEqual(hashes(path), digest.digest_source_hash(GroundStore(path)))
                self.assertEqual(hashes.parsed_bytes - read, path.stat().st_size - size, "only the appended line")
                read = hashes.parsed_bytes
            unchanged = hashes(path)
            self.assertEqual(hashes.parsed_bytes, read)
            with path.open("ab") as stream:
                stream.write(b'{"record_type": "GroundFact", "fact_kind": "title_bl')
            self.assertEqual(hashes(path), unchanged, "a line still being written waits")
            path.write_bytes(path.read_bytes()[:size])
            self.assertEqual(hashes(path), digest.digest_source_hash(GroundStore(path)), "a shorter stream is read again")


if __name__ == "__main__":
    unittest.main()
