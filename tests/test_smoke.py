"""交付闭环冒烟测试（unittest，无 pytest 依赖）。

覆盖三条交付主链：
1. ``python -m cdm_ir`` 入口与 ``list`` / ``preview`` 子命令可执行；
2. L0 ``cdm_ir.artifacts`` 模块存在且产物满足层清单契约（含 CLI 单跑）；
3. 桌面回退清单 ``capabilities.dump.json`` 与权威注册表一致；
4. ``cdm_ir.vnext.cli`` 在声明依赖安装后可以 import（历史上缺 matplotlib）。

运行::

    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run(args: list[str], *, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    env.pop("CDM_IR_YOLO_CONFIG", None)
    return subprocess.run(
        args,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_fake_inputs(root: Path) -> dict[str, Path]:
    """Create a minimal but structurally faithful L0 input set."""

    drawing = root / "drawing.dwg"
    drawing.write_bytes(b"AC1032 smoke-test drawing payload\n")
    dwg_sha = _sha256(drawing)

    libre = root / "libre"
    (libre / "raw").mkdir(parents=True)
    (libre / "objects.jsonl").write_text('{"handle":"A1","dxf":"LINE"}\n', encoding="utf-8")
    (libre / "classes.jsonl").write_text("", encoding="utf-8")
    (libre / "errors.jsonl").write_text("", encoding="utf-8")
    (libre / "export_state.json").write_text('{"export_succeeded": true}\n', encoding="utf-8")
    (libre / "summary.json").write_text('{"objects": 1}\n', encoding="utf-8")
    raw_bytes = b'{"OBJECTS": [{"type": "LINE"}], "FILEHEADER": {"version": "AC1032"}}'
    (libre / "raw" / "libredwg.json").write_bytes(raw_bytes)
    (libre / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "0.1.0",
                "parser": "libredwg",
                "export_succeeded": True,
                "source": {
                    "path": str(drawing),
                    "sha256": dwg_sha,
                    "size": drawing.stat().st_size,
                    "dwg_version": "AC1032",
                },
                "raw": {
                    "file": "raw/libredwg.json",
                    "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                    "size": len(raw_bytes),
                },
                "outputs": {
                    "objects": "objects.jsonl",
                    "classes": "classes.jsonl",
                    "summary": "summary.json",
                    "errors": "errors.jsonl",
                    "export_state": "export_state.json",
                },
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    objectarx = root / "objectarx"
    objectarx.mkdir()
    detail_names = (
        "database_objects.jsonl",
        "entities.jsonl",
        "block_records.jsonl",
        "symbol_records.jsonl",
        "layouts.jsonl",
        "dictionary_entries.jsonl",
    )
    for name in detail_names:
        (objectarx / name).write_text('{"handle":"A1"}\n', encoding="utf-8")
    (objectarx / "summary.json").write_text('{"record_count": 1}\n', encoding="utf-8")
    (objectarx / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "0.1.0",
                "objectarx_version": "2024",
                "export_succeeded": True,
                "source": {
                    "sha256": dwg_sha,
                    "insunits": 4,
                    "measurement_system": 1,
                    "original_dwg_version": "AC1032",
                },
                "outputs": {name.split(".")[0]: name for name in detail_names},
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    cad_ir = root / "cad-ir"
    cad_ir.mkdir()
    (cad_ir / "manifest.json").write_text("{}\n", encoding="utf-8")
    return {
        "drawing": drawing,
        "libre": libre,
        "objectarx": objectarx,
        "cad_ir": cad_ir,
        "dwg_sha": dwg_sha,
    }


class CliEntrypointTests(unittest.TestCase):
    def test_help_list_and_preview(self) -> None:
        help_result = _run([sys.executable, "-m", "cdm_ir", "--help"])
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("list", help_result.stdout)
        self.assertIn("preview", help_result.stdout)

        list_result = _run([sys.executable, "-m", "cdm_ir", "list", "--runnable"])
        self.assertEqual(list_result.returncode, 0, list_result.stderr)
        self.assertIn("L0_artifacts", list_result.stdout)

        preview_result = _run([sys.executable, "-m", "cdm_ir", "preview", "--help"])
        self.assertEqual(preview_result.returncode, 0, preview_result.stderr)


class DependencyClosureTests(unittest.TestCase):
    def test_vnext_cli_imports(self) -> None:
        # vnext.cli 的 import 闭包会拉起 cdm_ir.preview（matplotlib/Pillow），
        # 这条 import 曾经在只装 requirements.txt 的干净环境里失败。
        result = _run(
            [sys.executable, "-c", "import cdm_ir.vnext.cli; print('ok')"]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


class L0ArtifactTests(unittest.TestCase):
    def test_catalog_contract(self) -> None:
        from cdm_ir.artifacts import build_artifact_catalog

        with tempfile.TemporaryDirectory(prefix="cdm-ir-l0-") as tmp:
            root = Path(tmp)
            inputs = build_fake_inputs(root)
            output = root / "artifacts"
            manifest = build_artifact_catalog(
                inputs["drawing"], inputs["libre"], inputs["objectarx"], output
            )
            summary = manifest["content_summary"]
            self.assertEqual(manifest["package_kind"], "cdm-ir-l0-artifacts")
            self.assertEqual(len(manifest["artifact_fingerprint"]), 64)
            self.assertEqual(
                summary["artifact_revision_id"],
                "artifact-revision:sha256:" + inputs["dwg_sha"],
            )
            self.assertEqual(summary["drawing_artifacts"], 1)
            self.assertEqual(summary["artifact_revisions"], 1)
            self.assertEqual(summary["raw_exports"], 2)
            self.assertEqual(summary["artifact_relations"], 3)
            self.assertEqual(summary["engines"], ["libredwg", "objectarx"])
            for name in manifest["outputs"].values():
                self.assertTrue((output / name).is_file(), name)
            records = (
                output / "raw_exports.jsonl"
            ).read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(records), 2)
            relations = (
                output / "artifact_relations.jsonl"
            ).read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(relations), 3)

    def test_l0_runs_through_cli(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cdm-ir-l0-cli-") as tmp:
            root = Path(tmp)
            inputs = build_fake_inputs(root)
            output = root / "project"
            result = _run(
                [
                    sys.executable,
                    "-m",
                    "cdm_ir",
                    "run",
                    "--only",
                    "L0_artifacts",
                    "--output-root",
                    str(output),
                    "--dwg",
                    str(inputs["drawing"]),
                    "--libredwg-root",
                    str(inputs["libre"]),
                    "--libredwg-cad-ir-root",
                    str(inputs["cad_ir"]),
                    "--objectarx-root",
                    str(inputs["objectarx"]),
                ]
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("L0_artifacts", result.stdout)
            manifest_path = output / "artifacts" / "manifest.json"
            self.assertTrue(manifest_path.is_file())
            summary = json.loads(manifest_path.read_text(encoding="utf-8"))[
                "content_summary"
            ]
            self.assertEqual(summary["artifact_revision_id"],
                             "artifact-revision:sha256:" + inputs["dwg_sha"])


class DesktopFixtureTests(unittest.TestCase):
    def test_capabilities_dump_is_current(self) -> None:
        result = _run(
            [
                sys.executable,
                "desktop/dsh/scripts/export-capabilities-dump.py",
                "--check",
            ]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
