#!/usr/bin/env python3
"""Verify that final HEAD is a report-only child of the tested source commit."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "verification" / "release-gate-round4.json"
CORE_REPORTS = {
    "verification/architecture-audit-round4.json",
    "verification/release-gate-round4.json",
    "verification/source-integrity-round4.json",
    "verification/test-report-round4.json",
}
LIVE_REPORTS = {
    "verification/live-example-report-round4.json",
    "verification/real-y7-report-round4.json",
}
ALLOWED = CORE_REPORTS | LIVE_REPORTS


def git(*args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=ROOT, text=True, capture_output=True, check=True
    ).stdout.strip()


def main() -> int:
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    head = git("rev-parse", "HEAD")
    parent = git("rev-parse", "HEAD^")
    tree = git("rev-parse", "HEAD^^{tree}")
    changed = set(git("diff", "--name-only", "HEAD^", "HEAD").splitlines())
    checks = {
        "head_is_direct_child": parent == report["tested_commit"] == report["report_parent"],
        "tested_tree_matches": tree == report["tested_tree"],
        "report_only_diff": bool(changed) and changed <= ALLOWED,
        "all_expected_reports_present": CORE_REPORTS <= changed and bool(changed & LIVE_REPORTS),
        "working_tree_clean": not git("status", "--porcelain=v1", "-uall"),
    }
    payload = {
        "passed": all(checks.values()), "head": head, "parent": parent,
        "tested_commit": report["tested_commit"], "tested_tree": report["tested_tree"],
        "changed_files": sorted(changed), "checks": checks,
    }
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0 if payload["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
