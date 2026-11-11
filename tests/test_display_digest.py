"""``ui.show_sheet`` and ``ui.catalog.sheets`` check the project digest against Ground on every
call (``BridgeDisplayPort.get_digest``); the Ground hash behind the check is kept while
``facts.jsonl`` keeps its size, mtime and inode. Hash computations are counted, never timed."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cdm_ir.ground.models import GroundFact
from cdm_ir.kernel import RecordScope
from cdm_ir.kernel.contracts import RecordOrigin
from cdm_ir.vnext import digest
from cdm_ir.vnext.desktop_bridge.display import DisplayHub
from cdm_ir.vnext.runtime import ProjectRuntime


PROJECT_ID = "display-digest"
PROJECT = f"project:{PROJECT_ID}"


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
        real = digest.digest_source_hash

        def counted(store):
            self.hashes.append(store)
            return real(store)

        patcher = mock.patch.object(digest, "digest_source_hash", counted)
        patcher.start()
        self.addCleanup(patcher.stop)

    def append(self, name: str, kind: str, value: dict) -> None:
        self.runtime.ground.append(GroundFact(
            stable_key=f"ground.display-digest:{name}",
            scope=RecordScope(project_ref=PROJECT, drawing_ref="drawing:84194"),
            fact_kind=kind, value=value, producer="intake.test", producer_version="1.0.0",
            source_revision_hash=f"sha:{name}", origin=RecordOrigin.DETERMINISTIC,
        ))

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
        self.assertEqual(len(self.hashes), 3)
        refreshed = self.port.get_digest(PROJECT_ID)
        self.assertEqual([row["scale"] for row in refreshed["title_blocks"]], ["1:100"])
        self.assertEqual(len(self.hashes), 3)


if __name__ == "__main__":
    unittest.main()
