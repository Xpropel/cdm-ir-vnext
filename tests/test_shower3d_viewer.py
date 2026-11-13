"""The 3D viewer package (``cdm_ir/preview/assets/shower3d``).

The viewer's logic that runs without a browser (scene parsing, geometry and buffer generation,
pick encoding, camera and culling, the component info card) is tested in Node; this module runs
those files and checks what ``build_shower3d_web`` installs next to a scene.

    tests/shower3d_viewer/shower3d_engine.test.mjs   shower3d-engine.js
    tests/shower3d_viewer/shower3d_card.test.mjs     shower3d-card.js
    tests/shower3d_viewer/shower3d_core.test.mjs     shower3d-core.js, index.html, shower3d.js
    tests/shower3d_viewer/shower3d_stage.test.mjs    shower3d-stage.js (storey levels, axis grid,
                                                     drawing → storey, growth sequence, tour)

``shower3d-gl.js`` (WebGL calls) and ``shower3d.css`` need a browser: the headless-Chrome pass
``cadh_eval/harness/qa3d_viewer.mjs`` measures them.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from cdm_ir.preview.shower3d_web import (
    ASSET_FILENAMES,
    ASSET_SOURCE_DIR,
    WEB_VIEWER_VERSION,
    build_shower3d_web,
)

REPO = Path(__file__).resolve().parents[1]
NODE_TESTS = (
    "tests/shower3d_viewer/shower3d_engine.test.mjs",
    "tests/shower3d_viewer/shower3d_card.test.mjs",
    "tests/shower3d_viewer/shower3d_core.test.mjs",
    "tests/shower3d_viewer/shower3d_stage.test.mjs",
)
VIEWER_FILES = (
    "index.html",
    "shower3d-core.js",
    "shower3d-engine.js",
    "shower3d-card.js",
    "shower3d-stage.js",
    "shower3d-gl.js",
    "shower3d.js",
    "shower3d.css",
)


def _scene(schema_version: str, objects: list[dict]) -> dict:
    body = {
        "schema_id": f"cdm.shower3d_scene/{schema_version}",
        "schema_version": schema_version,
        "request": {"scope": "project", "scope_kind": "project", "project_refs": ["t"], "disciplines": [], "storey_refs": []},
        "complete": True,
        "empty": not objects,
        "objects": objects,
        "context_objects": [],
        "omissions": [],
        "counts": {"objects": len(objects), "context_objects": 0, "omissions": 0, "by_solid_type": {}},
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()
    body.update({"scene_id": f"scene:{digest[:24]}", "content_hash": digest})
    return body


def _write_scene(root: Path, scene: dict) -> str:
    scene_dir = root / "scenes" / scene["scene_id"].replace(":", "-")
    scene_dir.mkdir(parents=True)
    text = json.dumps(scene, ensure_ascii=False)
    (scene_dir / "scene.json").write_text(text, encoding="utf-8")
    (scene_dir / "scene.data.js").write_text("window.CDM_IR_3D_SCENE = " + text + ";\n", encoding="utf-8")
    (scene_dir / "manifest.json").write_text(json.dumps({
        "scene_id": scene["scene_id"], "content_hash": scene["content_hash"], "complete": True, "empty": scene["empty"],
        "scope": "project", "scope_kind": "project", "disciplines": [], "storey_refs": [], "request": scene["request"],
        "counts": scene["counts"], "files": {"data_js": "scene.data.js", "manifest": "manifest.json", "scene": "scene.json"},
    }), encoding="utf-8")
    return scene["scene_id"]


COLUMN = {
    "scene_object_id": "c1", "solid_id": "c1", "solid_type": "column", "discipline": "structure",
    "geometry": {"kind": "point_profile_extrusion", "origin": [1, 2], "profile": {"shape": "rectangle", "width_m": 0.6, "depth_m": 0.4}, "length_unit": "m"},
    "z_bottom_m": 0, "z_top_m": 3, "render_mode": "solid", "status": "evidenced",
}


class ViewerNodeTests(unittest.TestCase):
    def test_node_unit_tests_pass(self) -> None:
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed")
        for name in NODE_TESTS:
            self.assertTrue((REPO / name).is_file(), name)
        done = subprocess.run([node, "--test", *NODE_TESTS], cwd=REPO, capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, (done.stdout + done.stderr)[-6000:])
        self.assertRegex(done.stdout, r"fail 0")


class ViewerPackageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "3D_Shower"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_every_viewer_file_is_listed_and_installed(self) -> None:
        self.assertEqual(sorted(ASSET_FILENAMES), sorted(VIEWER_FILES))
        on_disk = sorted(path.name for path in ASSET_SOURCE_DIR.iterdir() if path.suffix in {".html", ".js", ".css"})
        self.assertEqual(on_disk, sorted(VIEWER_FILES), "a viewer file that is not in ASSET_FILENAMES is not shipped")
        package = build_shower3d_web(self.root, generated_at="2026-01-01T00:00:00+00:00")
        self.assertTrue((self.root / "index.html").is_file())
        for name in VIEWER_FILES:
            target = self.root / name if name == "index.html" else self.root / "assets" / name
            self.assertEqual(target.read_bytes(), (ASSET_SOURCE_DIR / name).read_bytes(), name)
            entry = package.manifest["assets"][name]
            self.assertEqual(entry["sha256"], hashlib.sha256(target.read_bytes()).hexdigest())
        self.assertEqual(package.manifest["viewer_version"], WEB_VIEWER_VERSION)

    def test_page_references_resolve_inside_the_package(self) -> None:
        build_shower3d_web(self.root, generated_at="2026-01-01T00:00:00+00:00")
        html = (self.root / "index.html").read_text(encoding="utf-8")
        refs = re.findall(r'(?:src|href)="([^"]+)"', html)
        self.assertIn("assets/shower3d-gl.js", refs)
        for ref in refs:
            self.assertFalse(ref.startswith(("http:", "https:", "//")), f"the viewer loads nothing from the network: {ref}")
            self.assertTrue((self.root / ref).is_file(), ref)

    def test_versions_agree(self) -> None:
        core = (ASSET_SOURCE_DIR / "shower3d-core.js").read_text(encoding="utf-8")
        app = (ASSET_SOURCE_DIR / "shower3d.js").read_text(encoding="utf-8")
        self.assertIn(f'const VERSION = "{WEB_VIEWER_VERSION}";', core)
        self.assertIn(f'const VIEWER_VERSION = "{WEB_VIEWER_VERSION}";', app)

    def test_scenes_of_both_schema_versions_are_indexed_unchanged(self) -> None:
        """The viewer upgrade does not touch the scene package format."""

        old = _write_scene(self.root, _scene("1.0.0", [COLUMN]))
        card = dict(COLUMN, scene_object_id="c2", solid_id="c2", display={
            "label": "KZ1 柱", "mark": "KZ1", "family": "column", "section": {"b_mm": 600, "h_mm": 400},
            "source": {"drawing_ids": ["S08"], "handles": ["1A"], "verification": "rule"},
            "review_findings": [{"finding_id": "RF-1", "title": "t"}],
        })
        new = _write_scene(self.root, _scene("1.1.0", [COLUMN, card]))
        before = {path: path.read_bytes() for path in sorted((self.root / "scenes").rglob("*")) if path.is_file()}
        package = build_shower3d_web(self.root, default_scene_id=new, generated_at="2026-01-01T00:00:00+00:00")
        self.assertEqual({entry["scene_id"] for entry in package.manifest["scenes"]}, {old, new})
        self.assertEqual(package.manifest["default_scene_id"], new)
        for path, content in before.items():
            self.assertEqual(path.read_bytes(), content, f"{path.name} was rewritten")
        data = (self.root / "manifest.data.js").read_text(encoding="utf-8")
        self.assertTrue(data.startswith("window.CDM_IR_3D_MANIFEST = "))


if __name__ == "__main__":
    unittest.main()
