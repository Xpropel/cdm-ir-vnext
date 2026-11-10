"""Building-model import in an isolated worker process.

The import pipeline (GroundFacts + CommitEngine per object) is pure-Python
CPU work that runs for minutes on real projects. Executed on a bridge
thread it starved every concurrent request of the GIL: during an import,
``view.*`` tools/invoke calls blew their 10s budget (measured 9.5-12.3s
against a 3.4s idle baseline). A separate process leaves the bridge's GIL
alone; the Ledger publish path is already cross-process safe (fcntl lock
on ``.cdm-ir-commit-bundles/.publish.lock`` plus flock'd JSONL appends).

Protocol: the worker prints one ``CADH_IMPORT_REPORT:{json}`` line on
stdout — the ``maybe_import_building_model`` report. Logs go to stderr.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

WORKER_TIMEOUT_SECONDS = 3600.0
REPORT_PREFIX = "CADH_IMPORT_REPORT:"
STDERR_TAIL_CHARS = 4000
_REPO_ROOT = Path(__file__).resolve().parents[3]


class ImportWorkerError(RuntimeError):
    """The worker process finished without producing a usable report."""


def run_import_worker(
    project_root: str | Path, *, timeout: float = WORKER_TIMEOUT_SECONDS
) -> dict[str, Any]:
    """Run one import out of process and return its report.

    Raises OSError when the interpreter cannot be spawned at all,
    subprocess.TimeoutExpired past ``timeout``, and ImportWorkerError when
    the worker exits without a report line (e.g. crashed before importing).
    """

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(_REPO_ROOT)]
        + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
    )
    command = [
        sys.executable,
        "-m",
        "cdm_ir.vnext.desktop_bridge.import_worker",
        "--project-root",
        str(project_root),
    ]
    completed = subprocess.run(
        command,
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    report = _parse_report(completed.stdout)
    if report is None:
        stderr_tail = (completed.stderr or "")[-2000:]
        raise ImportWorkerError(
            f"import worker exited with {completed.returncode} and no report;"
            f" stderr tail: {stderr_tail!r}"
        )
    # Worker logs go to stderr and would otherwise vanish on success; keep a
    # bounded tail so the parent can persist per-import diagnostics.
    report.setdefault("worker_stderr_tail", (completed.stderr or "")[-STDERR_TAIL_CHARS:])
    return report


def _parse_report(stdout: str) -> dict[str, Any] | None:
    for line in reversed((stdout or "").splitlines()):
        if not line.startswith(REPORT_PREFIX):
            continue
        try:
            payload = json.loads(line[len(REPORT_PREFIX):])
        except json.JSONDecodeError:
            return None
        return payload if isinstance(payload, dict) else None
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="run one building-model import")
    parser.add_argument("--project-root", required=True)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    from cdm_ir.vnext.runtime import ProjectRuntime

    started = time.monotonic()
    runtime = ProjectRuntime.open(args.project_root)
    report = runtime.maybe_import_building_model()
    report["worker_duration_ms"] = int((time.monotonic() - started) * 1000)
    print(REPORT_PREFIX + json.dumps(report, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
