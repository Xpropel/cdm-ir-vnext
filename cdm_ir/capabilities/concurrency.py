"""First-wave tool execution mode: fail-closed parallel vs exclusive.

The dsh kernel already schedules sibling calls. This module is the CAD-side
classifier that plugin registration and HTTP catalog rows must agree on.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from cdm_ir.capabilities.models import CapabilitySpec

PARALLEL = "parallel"
EXCLUSIVE = "exclusive"
# Kernel default is 10 (general coding agents). CAD invoke shares one Ground
# JSONL and one ThreadingHTTPServer; a typical independent-read fan-out is
# catalog + ui.state.get + plan.list + search. 4 covers that without saturating
# the bridge or the 8KB/result dsh pruner window.
DEFAULT_MAX_PARALLEL = 4
PRUNER_THRESHOLD_CHARS = 8192
PARALLEL_ROUND_MODEL_BUDGET_CHARS = DEFAULT_MAX_PARALLEL * PRUNER_THRESHOLD_CHARS


def is_strict_true(value: Any) -> bool:
    return value is True


def classify_execution_mode(
    *,
    read_only: Any = None,
    idempotent: Any = None,
    concurrency: Any = None,
) -> str:
    """Parallel only when read_only and idempotent are strict true.

    An explicit concurrency hint may only tighten to exclusive. Missing
    fields, illegal values, and unexpected types fail closed.
    """

    try:
        if not is_strict_true(read_only) or not is_strict_true(idempotent):
            return EXCLUSIVE
        hint = _concurrency_hint(concurrency)
        if hint in {"", PARALLEL}:
            return PARALLEL
        return EXCLUSIVE
    except Exception:
        return EXCLUSIVE


def suggested_concurrency(spec: CapabilitySpec) -> str:
    return classify_execution_mode(
        read_only=spec.read_only,
        idempotent=spec.idempotent,
    )


def envelope_char_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def cap_parallel_envelopes(
    envelopes: Sequence[Mapping[str, Any]],
    *,
    max_chars: int = PARALLEL_ROUND_MODEL_BUDGET_CHARS,
) -> list[dict[str, Any]]:
    """Keep each envelope, then drop data payloads if the round exceeds budget.

    Live model-visible size is also capped by the dsh tool-result pruner
    (8192 chars/result). This helper locks the same total for tests and any
    host that assembles a sibling batch.
    """

    rows = [dict(item) for item in envelopes]
    if envelope_char_size(rows) <= max_chars:
        return rows
    slimmed = [_slim_envelope(item) for item in rows]
    if envelope_char_size(slimmed) <= max_chars:
        return slimmed
    budget = max(256, max_chars // max(1, len(slimmed)))
    out: list[dict[str, Any]] = []
    for item in slimmed:
        encoded = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) <= budget:
            out.append(item)
            continue
        summary = str(item.get("summary") or "")[: max(0, budget - 64)]
        out.append({
            "ok": item.get("ok"),
            "status": item.get("status") or "truncated",
            "capability_id": item.get("capability_id"),
            "summary": summary,
            "warnings": list(item.get("warnings") or []) + ["parallel_round_budget"],
        })
    return out


def _slim_envelope(item: Mapping[str, Any]) -> dict[str, Any]:
    out = {key: item[key] for key in (
        "ok", "status", "capability_id", "summary", "counts", "refs", "warnings",
    ) if key in item}
    if "error" in item:
        out["error"] = item["error"]
    return out


def _concurrency_hint(value: Any) -> str:
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        return "invalid"
    folded = value.strip().casefold()
    if folded in {PARALLEL, EXCLUSIVE}:
        return folded
    return "invalid"


__all__ = [
    "DEFAULT_MAX_PARALLEL",
    "EXCLUSIVE",
    "PARALLEL",
    "PARALLEL_ROUND_MODEL_BUDGET_CHARS",
    "PRUNER_THRESHOLD_CHARS",
    "cap_parallel_envelopes",
    "classify_execution_mode",
    "envelope_char_size",
    "is_strict_true",
    "suggested_concurrency",
]
