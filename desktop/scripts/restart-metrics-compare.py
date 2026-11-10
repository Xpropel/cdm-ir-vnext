#!/usr/bin/env python3
"""Before/after latency comparison around the cold-start rework restart.

Baseline: the pre-restart access-log snapshot saved under
.runtime/baseline/pre-restart/ (taken 2026-08-27 00:57 +08:00, spanning the
user's real test session 22:43-00:06 where the in-thread building-model
import starved the GIL: POST /sessions up to 240s, tools/invoke 9.5-31s,
GET /sessions 132s).

After the unified restart, run:

    python3 desktop/scripts/restart-metrics-compare.py

"After" rows are taken from the live .runtime/logs/bridge-access.jsonl,
keeping only lines newer than the baseline snapshot's last timestamp (i.e.
post-restart traffic); pass --since ISO8601 to pin the boundary explicitly.
Output is one table per key route plus budget-violation and duplicate-rid
counts (the pre-BrokenPipe-patch double logging is visible in the baseline
and must be zero after).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASELINE = (
    REPO_ROOT / ".runtime/baseline/pre-restart/bridge-access.pre-restart.jsonl"
)
DEFAULT_CURRENT = REPO_ROOT / ".runtime/logs/bridge-access.jsonl"

# route key -> (label, matcher, violation budget in ms)
ROUTES: dict[str, tuple[str, Any, int | None]] = {
    "session_create": (
        "POST /sessions (cold start)",
        lambda r: r["method"] == "POST" and r["path"].rstrip("/").endswith("/sessions"),
        30_000,
    ),
    "session_list": (
        "GET /sessions",
        lambda r: r["method"] == "GET" and "/sessions?" in r["path"] + "?",
        5_000,
    ),
    "tool_invoke": (
        "POST tools/invoke",
        lambda r: r["method"] == "POST" and "/tools/invoke" in r["path"],
        10_000,
    ),
    "inbox": (
        "GET projects/*/inbox",
        lambda r: r["method"] == "GET" and r["path"].endswith("/inbox"),
        10_000,
    ),
    "session_message": (
        "POST sessions/*/messages",
        lambda r: r["method"] == "POST" and r["path"].endswith("/messages"),
        None,
    ),
}


def load_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        row.setdefault("method", "")
        row.setdefault("path", "")
        rows.append(row)
    return rows


def percentile(sorted_ms: list[float], pct: float) -> float:
    if not sorted_ms:
        return 0.0
    idx = min(len(sorted_ms) - 1, max(0, round(pct / 100 * (len(sorted_ms) - 1))))
    return sorted_ms[idx]


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"routes": {}, "duplicate_rids": 0, "total": len(rows)}
    seen: dict[str, set[int]] = {}
    for row in rows:
        # Preflights on a kept-alive connection could inherit the previous
        # request's rid before the do_OPTIONS fix; exclude OPTIONS entirely so
        # the metric keeps its BrokenPipe meaning (same rid, two statuses on a
        # real request) regardless of which server build wrote the log.
        if str(row.get("method") or "").upper() == "OPTIONS":
            continue
        rid = str(row.get("request_id") or "")
        if rid:
            seen.setdefault(rid, set()).add(int(row.get("status") or 0))
    # Pre-patch BrokenPipe wrote a phantom 500 next to the real 2xx for one
    # rid; count only that signature.
    out["duplicate_rids"] = sum(
        1 for statuses in seen.values()
        if any(s >= 500 for s in statuses) and any(s < 500 for s in statuses)
    )
    for key, (label, match, budget) in ROUTES.items():
        matched = [r for r in rows if match(r)]
        durations = sorted(float(r.get("duration_ms") or 0.0) for r in matched)
        worst = sorted(matched, key=lambda r: -float(r.get("duration_ms") or 0.0))[:3]
        out["routes"][key] = {
            "label": label,
            "count": len(matched),
            "p50_ms": percentile(durations, 50),
            "p90_ms": percentile(durations, 90),
            "max_ms": durations[-1] if durations else 0.0,
            "budget_ms": budget,
            "over_budget": (
                sum(1 for d in durations if budget is not None and d > budget)
            ),
            "evidence": [
                {
                    "ts": r.get("ts"),
                    "duration_ms": r.get("duration_ms"),
                    "status": r.get("status"),
                    "request_id": r.get("request_id"),
                }
                for r in worst
            ],
        }
    return out


def fmt_ms(value: float) -> str:
    return f"{value / 1000:.1f}s" if value >= 1000 else f"{value:.0f}ms"


def print_comparison(before: dict[str, Any], after: dict[str, Any]) -> None:
    header = (
        f"{'route':<28} {'n(pre/post)':>12} {'p50 pre→post':>16}"
        f" {'p90 pre→post':>16} {'max pre→post':>16} {'>budget pre/post':>17}"
    )
    print(header)
    print("-" * len(header))
    for key in ROUTES:
        b = before["routes"][key]
        a = after["routes"][key]
        budget = b["budget_ms"]
        over = (
            f"{b['over_budget']}/{a['over_budget']} (>{fmt_ms(budget)})"
            if budget is not None
            else "-"
        )
        print(
            f"{b['label']:<28} {b['count']:>5}/{a['count']:<6}"
            f" {fmt_ms(b['p50_ms']):>7}→{fmt_ms(a['p50_ms']):<8}"
            f" {fmt_ms(b['p90_ms']):>7}→{fmt_ms(a['p90_ms']):<8}"
            f" {fmt_ms(b['max_ms']):>7}→{fmt_ms(a['max_ms']):<8}"
            f" {over:>17}"
        )
    print(
        f"\nduplicate-status request_ids (BrokenPipe double log):"
        f" pre={before['duplicate_rids']} post={after['duplicate_rids']}"
        " (post must be 0)"
    )
    print("\nbaseline evidence (worst per route):")
    for key in ROUTES:
        for item in before["routes"][key]["evidence"][:1]:
            print(
                f"  {before['routes'][key]['label']}: {fmt_ms(float(item['duration_ms'] or 0))}"
                f" at {item['ts']} rid={item['request_id']}"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--current", type=Path, default=DEFAULT_CURRENT)
    parser.add_argument(
        "--since",
        default=None,
        help="ISO8601 lower bound for 'after' lines; default: newer than baseline",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    baseline_rows = load_rows(args.baseline)
    if not baseline_rows:
        print(f"no baseline rows at {args.baseline}", file=sys.stderr)
        return 2
    boundary = args.since or max(str(r.get("ts") or "") for r in baseline_rows)
    current_rows = [
        r for r in load_rows(args.current) if str(r.get("ts") or "") > boundary
    ]
    before = summarize(baseline_rows)
    after = summarize(current_rows)
    if args.json:
        print(json.dumps({"boundary": boundary, "before": before, "after": after},
                         ensure_ascii=False, indent=2))
        return 0
    span = f"{baseline_rows[0].get('ts')} .. {baseline_rows[-1].get('ts')}"
    print(f"baseline: {args.baseline.name} ({len(baseline_rows)} lines, {span})")
    print(f"after:    {args.current} ({len(current_rows)} lines newer than {boundary})\n")
    if not current_rows:
        print("no post-restart traffic yet; run again after the restart window.")
    print_comparison(before, after)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
