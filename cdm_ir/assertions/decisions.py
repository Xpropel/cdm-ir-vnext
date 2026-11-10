"""Append-only human decisions for assertion and property resolution."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping


SCHEMA_VERSION = "0.3.0"
DECISION_FILE = "human_decisions.jsonl"
DECISION_VALUE_UNSET = object()

SELECT_ASSERTION = "selected_assertion"
EXPLICIT_VALUE = "explicit_value"
KEEP_UNRESOLVED = "keep_unresolved"
DECISION_ACTIONS = frozenset((SELECT_ASSERTION, EXPLICIT_VALUE, KEEP_UNRESOLVED))


def record_human_decision(
    assertions_dir: str | Path,
    *,
    subject_ref: str,
    predicate: str,
    actor: str,
    selected_assertion_ref: str | None = None,
    explicit_value: Any = DECISION_VALUE_UNSET,
    decision_action: str | None = None,
    rationale: str | None = None,
    supersedes_ref: str | None = None,
) -> dict[str, Any]:
    """Append one auditable decision without rewriting source assertions.

    A decision may select an existing assertion, provide an explicitly human-
    sourced value, or deliberately keep the property unresolved.  When a
    resolution package is present, its identity and candidate assertion IDs
    are captured so that later rebuilds cannot silently apply a stale choice.
    """

    subject_ref = subject_ref.strip()
    predicate = predicate.strip()
    actor = actor.strip()
    if not subject_ref or not predicate or not actor:
        raise ValueError("subject_ref, predicate, and actor are required")
    action = _decision_action(
        decision_action,
        selected_assertion_ref=selected_assertion_ref,
        explicit_value=explicit_value,
    )
    root = Path(assertions_dir).expanduser().resolve()
    if (root / "resolution_candidates.jsonl").is_file() and not (
        root / "assertions.jsonl"
    ).is_file():
        raise ValueError(
            "record_human_decision writes to the assertion graph, "
            "not the resolution package"
        )
    root.mkdir(parents=True, exist_ok=True)
    resolution = _find_resolution_candidate(root, subject_ref, predicate)
    if (root / "resolution_candidates.jsonl").is_file() and resolution is None:
        raise ValueError(
            f"No ResolutionCandidate exists for {subject_ref!r} / {predicate!r}"
        )
    candidate_refs = tuple(
        str(ref)
        for ref in ((resolution or {}).get("candidate_assertion_refs") or [])
        if ref
    )
    if (
        action == SELECT_ASSERTION
        and resolution is not None
        and selected_assertion_ref not in candidate_refs
    ):
        raise ValueError("selected_assertion_ref is not a candidate for this property")

    existing = load_human_decisions(root)
    latest = latest_decisions_by_property(existing).get((subject_ref, predicate))
    if supersedes_ref is None and latest:
        supersedes_ref = str(latest.get("decision_id") or "") or None
    elif supersedes_ref:
        superseded = next(
            (
                item
                for item in existing
                if str(item.get("decision_id") or "") == supersedes_ref
            ),
            None,
        )
        if superseded is None:
            raise ValueError("supersedes_ref does not identify an existing decision")
        superseded_key = (
            str(superseded.get("subject_ref") or ""),
            str(superseded.get("predicate") or ""),
        )
        if superseded_key != (subject_ref, predicate):
            raise ValueError("A decision may supersede only the same subject property")
        latest_ref = str((latest or {}).get("decision_id") or "")
        if latest_ref and supersedes_ref != latest_ref:
            raise ValueError("supersedes_ref must identify the current property decision")

    decided_at = datetime.now(timezone.utc).isoformat()
    decision_seed = {
        "subject_ref": subject_ref,
        "predicate": predicate,
        "actor": actor,
        "decided_at": decided_at,
        "decision_action": action,
        "selected_assertion_ref": selected_assertion_ref,
        "explicit_value": (
            explicit_value if explicit_value is not DECISION_VALUE_UNSET else None
        ),
        "supersedes_ref": supersedes_ref,
    }
    decision_id = "human-decision:" + _digest(_canonical(decision_seed))
    record = {
        "schema_version": SCHEMA_VERSION,
        "object_type": "HumanDecision",
        "decision_id": decision_id,
        "revision": 1,
        "subject_ref": subject_ref,
        "predicate": predicate,
        "target_resolution_candidate_ref": (
            (resolution or {}).get("resolution_candidate_id")
        ),
        "candidate_assertion_refs_snapshot": list(candidate_refs),
        "selected_assertion_ref": selected_assertion_ref,
        "explicit_value": (
            explicit_value if explicit_value is not DECISION_VALUE_UNSET else None
        ),
        "decision_action": action,
        # Retained for records written by the earlier decision API.
        "decision_status": action,
        "actor": actor,
        "rationale": rationale,
        "decided_at": decided_at,
        "supersedes_ref": supersedes_ref,
    }
    record["content_hash"] = hashlib.sha256(
        _canonical(record).encode("utf-8")
    ).hexdigest()
    with (root / DECISION_FILE).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
        stream.write("\n")
    return record


def load_human_decisions(assertions_dir: str | Path) -> list[dict[str, Any]]:
    """Read the append-only decision stream; an absent stream means no decisions."""

    path = Path(assertions_dir).expanduser().resolve() / DECISION_FILE
    return list(_read_jsonl(path))


def latest_decisions_by_property(
    decisions: Iterable[Mapping[str, Any]],
) -> dict[tuple[str, str], Mapping[str, Any]]:
    """Return the latest non-superseded decision for each subject property."""

    items = [dict(item) for item in decisions]
    superseded = {
        str(item.get("supersedes_ref"))
        for item in items
        if item.get("supersedes_ref")
    }
    latest: dict[tuple[str, str], Mapping[str, Any]] = {}
    for item in sorted(
        items,
        key=lambda value: (
            str(value.get("decided_at") or ""),
            str(value.get("decision_id") or ""),
        ),
    ):
        decision_id = str(item.get("decision_id") or "")
        subject_ref = str(item.get("subject_ref") or "")
        predicate = str(item.get("predicate") or "")
        if decision_id in superseded or not subject_ref or not predicate:
            continue
        latest[(subject_ref, predicate)] = item
    return latest


def ensure_decision_store(assertions_dir: str | Path) -> Path:
    """Create the append-only stream when a project has no human decisions yet."""

    root = Path(assertions_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    path = root / DECISION_FILE
    path.touch(exist_ok=True)
    return path


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _decision_action(
    requested: str | None,
    *,
    selected_assertion_ref: str | None,
    explicit_value: Any,
) -> str:
    action = requested
    if action is None:
        if selected_assertion_ref:
            action = SELECT_ASSERTION
        elif explicit_value is not DECISION_VALUE_UNSET:
            action = EXPLICIT_VALUE
        else:
            raise ValueError(
                "Select an assertion, provide an explicit value, or keep unresolved"
            )
    if action not in DECISION_ACTIONS:
        raise ValueError(f"Unsupported decision_action: {action!r}")
    has_selection = bool(selected_assertion_ref)
    has_explicit_value = explicit_value is not DECISION_VALUE_UNSET
    if action == SELECT_ASSERTION and (not has_selection or has_explicit_value):
        raise ValueError("selected_assertion requires exactly one assertion reference")
    if action == EXPLICIT_VALUE and (has_selection or not has_explicit_value):
        raise ValueError("explicit_value requires exactly one human-sourced value")
    if action == KEEP_UNRESOLVED and (has_selection or has_explicit_value):
        raise ValueError("keep_unresolved does not accept a selected assertion or value")
    return action


def _find_resolution_candidate(
    root: Path,
    subject_ref: str,
    predicate: str,
) -> dict[str, Any] | None:
    path = root / "resolution_candidates.jsonl"
    for item in _read_jsonl(path):
        if (
            str(item.get("subject_ref") or "") == subject_ref
            and str(item.get("predicate") or "") == predicate
        ):
            return item
    return None


def _canonical(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


from cdm_ir.core.io import iter_jsonl as _read_jsonl  # noqa: E402（IO 收敛到 core）
