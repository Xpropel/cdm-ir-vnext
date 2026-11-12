"""Repeated ids in a project's solid and candidate rows (``shower3d_project.load_project_scene_inputs``).

A row repeated with identical content is one row. An id carried by rows whose content differs is
ambiguous: the solids it touches are left unbound and recorded as omissions, and the rest of the
project still loads.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from cdm_ir.preview.shower3d_project import (
    CANDIDATES_REL,
    SOLIDS_REL,
    ProjectLoadError,
    load_project_scene_inputs,
)


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _solid(solid_id: str, candidate_id: str, **extra: Any) -> dict[str, Any]:
    return {"solid_id": solid_id, "solid_type": "beam", "candidate_group_id": candidate_id, **extra}


def _candidate(candidate_id: str, **extra: Any) -> dict[str, Any]:
    return {"candidate_group_id": candidate_id, "candidate_kind": "beam", **extra}


class DuplicateIdTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_identical_repeats_are_one_row_and_differing_repeats_are_left_out(self) -> None:
        _write_jsonl(self.root / SOLIDS_REL, [
            _solid("solid:a", "cg:a"),
            _solid("solid:a", "cg:a"),
            _solid("solid:b", "cg:b"),
            _solid("solid:c", "cg:c"),
            _solid("solid:d", "cg:a", note="first"),
            _solid("solid:d", "cg:a", note="second"),
        ])
        _write_jsonl(self.root / CANDIDATES_REL, [
            _candidate("cg:a"),
            _candidate("cg:b", width=3),
            _candidate("cg:b", width=3),
            _candidate("cg:c", width=3),
            _candidate("cg:c", width=2),
        ])

        inputs = load_project_scene_inputs(self.root, project_ref="p")

        bound = {item.solid["solid_id"]: item.candidate for item in inputs.adapter_inputs}
        self.assertEqual(sorted(bound), ["solid:a", "solid:b"])
        self.assertEqual(bound["solid:b"], _candidate("cg:b", width=3))
        reasons = {(item.reason, item.object_ref) for item in inputs.omissions}
        self.assertIn(("solid_id_conflict", "solid:d"), reasons)
        self.assertIn(("candidate_group_id_conflict", "solid:c"), reasons)

    def test_a_project_with_only_conflicting_rows_still_fails_to_load(self) -> None:
        _write_jsonl(self.root / SOLIDS_REL, [
            _solid("solid:d", "cg:a", note="first"),
            _solid("solid:d", "cg:a", note="second"),
        ])
        _write_jsonl(self.root / CANDIDATES_REL, [_candidate("cg:a")])

        with self.assertRaises(ProjectLoadError):
            load_project_scene_inputs(self.root, project_ref="p")


if __name__ == "__main__":
    unittest.main()
