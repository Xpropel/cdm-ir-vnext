"""Apply append-only HumanDecision records to an immutable assertion graph.

The pure ``resolve_property_decisions`` function is the integration boundary.
It keeps source assertions and competing candidates intact while producing
effective resolution records, explicit adoption records, and the property
selection records consumed by L6.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .decisions import (
    DECISION_FILE,
    EXPLICIT_VALUE,
    KEEP_UNRESOLVED,
    SELECT_ASSERTION,
    latest_decisions_by_property,
    load_human_decisions,
)


SCHEMA_VERSION = "0.3.0"


def resolve_property_decisions(
    assertions: Iterable[Mapping[str, Any]],
    resolutions: Iterable[Mapping[str, Any]],
    decisions: Iterable[Mapping[str, Any]],
    conflicts: Iterable[Mapping[str, Any]] = (),
) -> dict[str, list[dict[str, Any]]]:
    """Resolve human choices without changing any source assertion record.

    The returned ``property_selections`` collection is authoritative for L6.
    ``effective_assertions`` contains the untouched source assertions plus an
    explicitly human-sourced assertion only when a decision supplies a value.
    Every competing source assertion remains present and receives a separate
    adoption record instead of having its original status overwritten.
    """

    source_assertions = [dict(item) for item in assertions]
    source_resolutions = [dict(item) for item in resolutions]
    decision_records = [dict(item) for item in decisions]
    conflict_records = [dict(item) for item in conflicts]

    assertions_by_id = {
        str(item.get("assertion_id") or ""): item
        for item in source_assertions
        if item.get("assertion_id")
    }
    conflicts_by_key: dict[tuple[str, str], list[str]] = defaultdict(list)
    for conflict in conflict_records:
        key = _property_key(conflict)
        conflict_ref = str(conflict.get("conflict_id") or "")
        if all(key) and conflict_ref:
            conflicts_by_key[key].append(conflict_ref)

    latest = latest_decisions_by_property(decision_records)
    effective_resolutions: list[dict[str, Any]] = []
    synthetic_assertions: list[dict[str, Any]] = []
    active_results: dict[str, dict[str, Any]] = {}

    for source_resolution in source_resolutions:
        key = _property_key(source_resolution)
        decision = latest.get(key)
        if decision is None:
            effective_resolutions.append(_automatic_resolution(source_resolution))
            continue
        effective, synthetic, application = _apply_active_decision(
            source_resolution,
            decision,
            assertions_by_id,
        )
        effective_resolutions.append(effective)
        if synthetic is not None:
            synthetic_assertions.append(synthetic)
            assertions_by_id[str(synthetic["assertion_id"])] = synthetic
        decision_ref = str(decision.get("decision_id") or "")
        if decision_ref:
            active_results[decision_ref] = application

    effective_assertions = [*source_assertions, *synthetic_assertions]
    effective_assertions_by_id = {
        str(item.get("assertion_id") or ""): item
        for item in effective_assertions
        if item.get("assertion_id")
    }
    property_selections = [
        _property_selection(
            resolution,
            assertions_by_id=effective_assertions_by_id,
            conflict_refs=tuple(conflicts_by_key.get(_property_key(resolution), ())),
        )
        for resolution in effective_resolutions
    ]
    property_selection_by_key = {
        _property_key(item): item for item in property_selections
    }
    assertion_adoptions = _assertion_adoptions(
        effective_assertions,
        effective_resolutions,
        effective_assertions_by_id,
    )
    decision_applications = _decision_applications(
        decision_records,
        latest=latest,
        active_results=active_results,
        property_selection_by_key=property_selection_by_key,
    )
    return {
        "effective_assertions": effective_assertions,
        "resolution_candidates": effective_resolutions,
        "assertion_adoptions": assertion_adoptions,
        "property_selections": property_selections,
        "decision_applications": decision_applications,
        "synthetic_assertions": synthetic_assertions,
    }


# Files that were previously byte-identical copies of the L5 assertions
# package.  They are now stored as references (path + content hash) plus a
# small delta (synthetic human assertions), never re-copied.
REFERENCED_ASSERTION_FILES = (
    "assertions.jsonl",
    "conflicts.jsonl",
    "evidence.jsonl",
    "derivation_runs.jsonl",
)
SYNTHETIC_ASSERTIONS_FILE = "synthetic_assertions.jsonl"


def apply_human_decisions(
    assertions_dir: str | Path,
    output_dir: str | Path,
    *,
    materialize_reference_copies: bool = False,
) -> dict[str, Any]:
    """Materialize a decision-resolved assertion package for downstream use.

    By default the package stores only the resolution delta (selections,
    adoptions, applications, synthetic human assertions) plus content-hashed
    references to the immutable L5 files.  ``materialize_reference_copies``
    restores the legacy full copies (rollback switch).
    """

    source = Path(assertions_dir).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    if source == destination:
        raise ValueError("output_dir must differ from the immutable assertions_dir")

    assertions = list(_read_jsonl(source / "assertions.jsonl"))
    resolutions = list(_read_jsonl(source / "resolution_candidates.jsonl"))
    conflicts = list(_read_jsonl(source / "conflicts.jsonl"))
    decisions = load_human_decisions(source)
    result = resolve_property_decisions(
        assertions,
        resolutions,
        decisions,
        conflicts,
    )

    destination.mkdir(parents=True, exist_ok=True)
    _write_jsonl(
        destination / "resolution_candidates.jsonl",
        result["resolution_candidates"],
    )
    _write_jsonl(
        destination / "assertion_adoptions.jsonl",
        result["assertion_adoptions"],
    )
    _write_jsonl(
        destination / "property_selections.jsonl",
        result["property_selections"],
    )
    _write_jsonl(
        destination / "decision_applications.jsonl",
        result["decision_applications"],
    )
    _write_jsonl(destination / DECISION_FILE, decisions)
    _write_jsonl(
        destination / SYNTHETIC_ASSERTIONS_FILE,
        result["synthetic_assertions"],
    )

    references: dict[str, dict[str, Any]] = {}
    for filename in REFERENCED_ASSERTION_FILES:
        referenced = source / filename
        references[filename] = {
            "path": str(referenced),
            "content_sha256": _file_sha256(referenced),
            "exists": referenced.is_file(),
        }
    if materialize_reference_copies:
        _write_jsonl(
            destination / "assertions.jsonl", result["effective_assertions"]
        )
        _write_jsonl(destination / "conflicts.jsonl", conflicts)
        _write_jsonl(
            destination / "evidence.jsonl",
            _read_jsonl(source / "evidence.jsonl"),
        )
        _write_jsonl(
            destination / "derivation_runs.jsonl",
            _read_jsonl(source / "derivation_runs.jsonl"),
        )
    else:
        for filename in REFERENCED_ASSERTION_FILES:
            stale = destination / filename
            if stale.exists():
                stale.unlink()

    application_counts = Counter(
        str(item.get("application_status") or "unknown")
        for item in result["decision_applications"]
    )
    selection_counts = Counter(
        str(item.get("selection_status") or "unknown")
        for item in result["property_selections"]
    )
    adoption_counts = Counter(
        str(item.get("adoption_status") or "unknown")
        for item in result["assertion_adoptions"]
    )
    summary = {
        "schema_version": SCHEMA_VERSION,
        "source_assertions": len(assertions),
        "synthetic_human_assertions": len(result["synthetic_assertions"]),
        "effective_assertions": len(result["effective_assertions"]),
        "resolution_candidates": len(result["resolution_candidates"]),
        "human_decisions": len(decisions),
        "decision_applications_by_status": dict(sorted(application_counts.items())),
        "property_selections_by_status": dict(sorted(selection_counts.items())),
        "assertion_adoptions_by_status": dict(sorted(adoption_counts.items())),
        "conflicts_retained": len(conflicts),
    }
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": "cdm-ir-human-resolved-assertion-package",
        "source_assertions_dir": str(source),
        "resolution_rule": (
            "property_selections_are_authoritative_for_l6_and_source_"
            "assertions_remain_immutable"
        ),
        "human_value_rule": (
            "explicit_values_are_human_input_assertions_without_drawing_evidence"
        ),
        "conflict_rule": "competing_assertions_and_conflict_records_are_retained",
        "storage_rule": (
            "immutable_l5_files_are_referenced_with_content_hashes_"
            "and_only_the_resolution_delta_is_materialized"
        ),
        "outputs": {
            "resolution_candidates": "resolution_candidates.jsonl",
            "assertion_adoptions": "assertion_adoptions.jsonl",
            "property_selections": "property_selections.jsonl",
            "human_decisions": DECISION_FILE,
            "decision_applications": "decision_applications.jsonl",
            "synthetic_assertions": SYNTHETIC_ASSERTIONS_FILE,
            **(
                {
                    "assertions": "assertions.jsonl",
                    "conflicts": "conflicts.jsonl",
                    "evidence": "evidence.jsonl",
                    "derivation_runs": "derivation_runs.jsonl",
                }
                if materialize_reference_copies
                else {}
            ),
            "summary": "summary.json",
        },
        "references": references,
        "reader_api": {
            "effective_assertions": (
                "cdm_ir.assertions.resolution.iter_resolved_assertions"
            ),
            "referenced_files": (
                "cdm_ir.assertions.resolution.resolution_source_path"
            ),
        },
        "reference_copies_materialized": materialize_reference_copies,
        "content_summary": summary,
    }
    _write_json(destination / "summary.json", summary)
    _write_json(destination / "manifest.json", manifest)
    return manifest


def resolution_source_path(
    resolution_dir: str | Path,
    filename: str,
) -> Path:
    """Locate one resolution input file: local copy or manifest reference.

    Legacy packages that still carry full copies resolve to the local file;
    reference-only packages resolve to the immutable L5 file recorded (with
    content hash) in the package manifest.
    """

    root = Path(resolution_dir).expanduser().resolve()
    local = root / filename
    if local.is_file():
        return local
    manifest_path = root / "manifest.json"
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        reference = (manifest.get("references") or {}).get(filename) or {}
        referenced = reference.get("path")
        if referenced:
            return Path(str(referenced))
        source_dir = manifest.get("source_assertions_dir")
        if source_dir:
            return Path(str(source_dir)) / filename
    return local


def iter_resolution_records(
    resolution_dir: str | Path,
    filename: str,
) -> Iterable[dict[str, Any]]:
    """Iterate one referenced-or-local resolution input file."""

    return _read_jsonl(resolution_source_path(resolution_dir, filename))


def iter_resolved_assertions(
    resolution_dir: str | Path,
) -> Iterable[dict[str, Any]]:
    """Yield the effective assertions: immutable L5 records + human delta.

    Order matches the legacy materialized ``assertions.jsonl`` exactly
    (source assertions first, synthetic human assertions appended).
    """

    root = Path(resolution_dir).expanduser().resolve()
    local = root / "assertions.jsonl"
    if local.is_file():
        yield from _read_jsonl(local)
        return
    yield from _read_jsonl(resolution_source_path(root, "assertions.jsonl"))
    yield from _read_jsonl(root / SYNTHETIC_ASSERTIONS_FILE)


def verify_resolution_references(
    resolution_dir: str | Path,
) -> dict[str, Any]:
    """Re-hash referenced L5 files and compare with the recorded hashes.

    证据链无损对账：referenced 文件当前 sha256 必须与建包时记录一致。
    """

    root = Path(resolution_dir).expanduser().resolve()
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    results: dict[str, Any] = {}
    for filename, reference in (manifest.get("references") or {}).items():
        path = Path(str(reference.get("path") or ""))
        current = _file_sha256(path)
        results[filename] = {
            "path": str(path),
            "recorded_sha256": reference.get("content_sha256"),
            "current_sha256": current,
            "intact": current == reference.get("content_sha256"),
        }
    results["all_intact"] = all(
        item["intact"] for key, item in results.items() if key != "all_intact"
    )
    return results


def _file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def load_property_selections(
    resolved_assertions_dir: str | Path,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Load the authoritative L6 property-selection map."""

    root = Path(resolved_assertions_dir).expanduser().resolve()
    return {
        _property_key(item): item
        for item in _read_jsonl(root / "property_selections.jsonl")
        if all(_property_key(item))
    }


def _apply_active_decision(
    source_resolution: Mapping[str, Any],
    decision: Mapping[str, Any],
    assertions_by_id: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any]]:
    resolution = dict(source_resolution)
    resolution["schema_version"] = SCHEMA_VERSION
    resolution["automatic_selected_assertion_ref"] = source_resolution.get(
        "selected_assertion_ref"
    )
    decision_ref = str(decision.get("decision_id") or "")
    resolution_ref = str(source_resolution.get("resolution_candidate_id") or "")
    resolution["decision_ref"] = decision_ref or None
    resolution["selection_basis"] = "human_decision"

    stale_reason = _stale_decision_reason(source_resolution, decision)
    if stale_reason:
        resolution["selected_assertion_ref"] = None
        resolution["status"] = "human_decision_requires_reconfirmation"
        return resolution, None, {
            "application_status": "requires_reconfirmation",
            "reason_code": stale_reason,
            "target_resolution_candidate_ref": resolution_ref or None,
            "selected_assertion_ref": None,
        }

    action = str(
        decision.get("decision_action")
        or decision.get("decision_status")
        or ""
    )
    candidate_refs = [
        str(ref)
        for ref in (source_resolution.get("candidate_assertion_refs") or [])
        if ref
    ]
    if action == SELECT_ASSERTION:
        selected_ref = str(decision.get("selected_assertion_ref") or "")
        selected = assertions_by_id.get(selected_ref)
        if (
            not selected_ref
            or selected_ref not in candidate_refs
            or selected is None
            or _property_key(selected) != _property_key(source_resolution)
        ):
            return _blocked_decision(
                resolution,
                resolution_ref,
                "selected_assertion_not_in_current_property_candidates",
            )
        resolution["selected_assertion_ref"] = selected_ref
        resolution["status"] = "human_selected_assertion"
        return resolution, None, {
            "application_status": "applied",
            "reason_code": "selected_existing_assertion",
            "target_resolution_candidate_ref": resolution_ref or None,
            "selected_assertion_ref": selected_ref,
        }

    if action == EXPLICIT_VALUE:
        if "explicit_value" not in decision:
            return _blocked_decision(
                resolution,
                resolution_ref,
                "explicit_value_missing_from_decision",
            )
        synthetic = _human_value_assertion(decision, source_resolution)
        synthetic_ref = str(synthetic["assertion_id"])
        resolution["candidate_assertion_refs"] = list(
            dict.fromkeys([*candidate_refs, synthetic_ref])
        )
        resolution["selected_assertion_ref"] = synthetic_ref
        resolution["status"] = "human_explicit_value"
        return resolution, synthetic, {
            "application_status": "applied",
            "reason_code": "explicit_human_value",
            "target_resolution_candidate_ref": resolution_ref or None,
            "selected_assertion_ref": synthetic_ref,
        }

    if action == KEEP_UNRESOLVED:
        resolution["selected_assertion_ref"] = None
        resolution["status"] = "human_kept_unresolved"
        return resolution, None, {
            "application_status": "applied",
            "reason_code": "human_preserved_unknown_or_conflict",
            "target_resolution_candidate_ref": resolution_ref or None,
            "selected_assertion_ref": None,
        }

    return _blocked_decision(
        resolution,
        resolution_ref,
        "unsupported_decision_action",
    )


def _blocked_decision(
    resolution: dict[str, Any],
    resolution_ref: str,
    reason_code: str,
) -> tuple[dict[str, Any], None, dict[str, Any]]:
    resolution["selected_assertion_ref"] = None
    resolution["status"] = "human_decision_not_applied"
    return resolution, None, {
        "application_status": "not_applied",
        "reason_code": reason_code,
        "target_resolution_candidate_ref": resolution_ref or None,
        "selected_assertion_ref": None,
    }


def _automatic_resolution(source: Mapping[str, Any]) -> dict[str, Any]:
    resolution = dict(source)
    resolution["schema_version"] = SCHEMA_VERSION
    resolution["automatic_selected_assertion_ref"] = source.get(
        "selected_assertion_ref"
    )
    resolution["decision_ref"] = None
    resolution["selection_basis"] = (
        "automatic_resolution"
        if source.get("selected_assertion_ref")
        else "unresolved_assertion_set"
    )
    return resolution


def _stale_decision_reason(
    resolution: Mapping[str, Any],
    decision: Mapping[str, Any],
) -> str | None:
    expected_resolution = decision.get("target_resolution_candidate_ref")
    current_resolution = resolution.get("resolution_candidate_id")
    if expected_resolution and expected_resolution != current_resolution:
        return "resolution_candidate_changed_since_decision"
    if "candidate_assertion_refs_snapshot" in decision:
        expected_candidates = {
            str(ref)
            for ref in (decision.get("candidate_assertion_refs_snapshot") or [])
            if ref
        }
        current_candidates = {
            str(ref)
            for ref in (resolution.get("candidate_assertion_refs") or [])
            if ref
        }
        if expected_candidates != current_candidates:
            return "candidate_assertion_set_changed_since_decision"
    return None


def _human_value_assertion(
    decision: Mapping[str, Any],
    resolution: Mapping[str, Any],
) -> dict[str, Any]:
    decision_ref = str(decision.get("decision_id") or "")
    value = decision.get("explicit_value")
    assertion_id = "assertion:human:" + _digest(
        decision_ref + "|" + _canonical(value)
    )
    record = {
        "schema_version": SCHEMA_VERSION,
        "object_type": "Assertion",
        "assertion_id": assertion_id,
        "subject_ref": str(resolution.get("subject_ref") or ""),
        "predicate": str(resolution.get("predicate") or ""),
        "value": value,
        "status": "adopted_by_human",
        "basis": "human_decision_explicit_value",
        "provenance_kind": "human_input",
        "evidence_refs": [],
        "observation_refs": [],
        "derivation_run_ref": None,
        "human_decision_ref": decision_ref,
        "confidence": None,
    }
    record["content_hash"] = _content_hash(record)
    return record


def _property_selection(
    resolution: Mapping[str, Any],
    *,
    assertions_by_id: Mapping[str, Mapping[str, Any]],
    conflict_refs: Sequence[str],
) -> dict[str, Any]:
    selected_ref = str(resolution.get("selected_assertion_ref") or "")
    selected = assertions_by_id.get(selected_ref) if selected_ref else None
    candidate_refs = tuple(
        str(ref)
        for ref in (resolution.get("candidate_assertion_refs") or [])
        if ref
    )
    status = _selection_status(resolution, bool(selected))
    property_selection_id = "property-selection:" + _digest(
        "|".join(_property_key(resolution))
    )
    record = {
        "schema_version": SCHEMA_VERSION,
        "object_type": "PropertySelection",
        "property_selection_id": property_selection_id,
        "revision": 1,
        "subject_ref": str(resolution.get("subject_ref") or ""),
        "predicate": str(resolution.get("predicate") or ""),
        "resolution_candidate_ref": resolution.get("resolution_candidate_id"),
        "selection_status": status,
        "selection_basis": resolution.get("selection_basis"),
        "has_selected_value": selected is not None,
        "selected_value": selected.get("value") if selected is not None else None,
        "selected_assertion_ref": selected_ref or None,
        "candidate_assertion_refs": list(candidate_refs),
        "alternative_assertion_refs": [
            ref for ref in candidate_refs if ref != selected_ref
        ],
        "selected_evidence_refs": list(
            (selected or {}).get("evidence_refs") or []
        ),
        "conflict_refs": list(conflict_refs),
        "decision_ref": resolution.get("decision_ref"),
    }
    record["content_hash"] = _content_hash(record)
    return record


def _selection_status(resolution: Mapping[str, Any], has_selection: bool) -> str:
    resolution_status = str(resolution.get("status") or "")
    if resolution_status in {
        "human_decision_requires_reconfirmation",
        "human_decision_not_applied",
    }:
        return "requires_human_reconfirmation"
    if resolution_status == "human_kept_unresolved":
        return "unresolved_by_human"
    if has_selection and resolution.get("decision_ref"):
        return "adopted_by_human"
    if has_selection:
        return "adopted_automatic"
    if "conflict" in resolution_status:
        return "conflict"
    return "unresolved"


def _assertion_adoptions(
    assertions: Sequence[Mapping[str, Any]],
    resolutions: Sequence[Mapping[str, Any]],
    assertions_by_id: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    referenced: set[str] = set()
    for resolution in resolutions:
        resolution_ref = str(resolution.get("resolution_candidate_id") or "")
        selected_ref = str(resolution.get("selected_assertion_ref") or "")
        selected = assertions_by_id.get(selected_ref) if selected_ref else None
        selected_value = (
            _canonical(selected.get("value")) if selected is not None else None
        )
        for assertion_ref in resolution.get("candidate_assertion_refs") or []:
            assertion_ref = str(assertion_ref)
            assertion = assertions_by_id.get(assertion_ref)
            if assertion is None:
                continue
            referenced.add(assertion_ref)
            if assertion_ref == selected_ref:
                adoption_status = (
                    "adopted_by_human"
                    if resolution.get("decision_ref")
                    else "adopted_automatic"
                )
                value_relation = "selected"
            elif (
                selected_value is not None
                and _canonical(assertion.get("value")) == selected_value
            ):
                adoption_status = "corroborating_assertion"
                value_relation = "equivalent_to_selection"
            elif selected_ref:
                adoption_status = "retained_alternative"
                value_relation = "alternative_to_selection"
            elif resolution.get("status") == "human_kept_unresolved":
                adoption_status = "retained_unresolved_by_human"
                value_relation = "unresolved"
            elif resolution.get("status") in {
                "human_decision_requires_reconfirmation",
                "human_decision_not_applied",
            }:
                adoption_status = "retained_pending_reconfirmation"
                value_relation = "unresolved"
            else:
                adoption_status = "retained_unresolved"
                value_relation = "unresolved"
            records.append(
                _adoption_record(
                    assertion_ref=assertion_ref,
                    assertion=assertion,
                    resolution_ref=resolution_ref or None,
                    adoption_status=adoption_status,
                    value_relation=value_relation,
                    decision_ref=resolution.get("decision_ref"),
                )
            )
    for assertion in assertions:
        assertion_ref = str(assertion.get("assertion_id") or "")
        if not assertion_ref or assertion_ref in referenced:
            continue
        records.append(
            _adoption_record(
                assertion_ref=assertion_ref,
                assertion=assertion,
                resolution_ref=None,
                adoption_status="unscoped_proposed",
                value_relation="not_grouped",
                decision_ref=None,
            )
        )
    return records


def _adoption_record(
    *,
    assertion_ref: str,
    assertion: Mapping[str, Any],
    resolution_ref: str | None,
    adoption_status: str,
    value_relation: str,
    decision_ref: Any,
) -> dict[str, Any]:
    record = {
        "schema_version": SCHEMA_VERSION,
        "object_type": "AssertionAdoption",
        "assertion_adoption_id": "assertion-adoption:"
        + _digest(assertion_ref + "|" + str(resolution_ref or "ungrouped")),
        "assertion_ref": assertion_ref,
        "subject_ref": assertion.get("subject_ref"),
        "predicate": assertion.get("predicate"),
        "resolution_candidate_ref": resolution_ref,
        "adoption_status": adoption_status,
        "value_relation_to_selection": value_relation,
        "decision_ref": decision_ref,
    }
    record["content_hash"] = _content_hash(record)
    return record


def _decision_applications(
    decisions: Sequence[Mapping[str, Any]],
    *,
    latest: Mapping[tuple[str, str], Mapping[str, Any]],
    active_results: Mapping[str, Mapping[str, Any]],
    property_selection_by_key: Mapping[tuple[str, str], Mapping[str, Any]],
) -> list[dict[str, Any]]:
    superseded_by = {
        str(item.get("supersedes_ref")): str(item.get("decision_id") or "")
        for item in decisions
        if item.get("supersedes_ref")
    }
    records: list[dict[str, Any]] = []
    for decision in decisions:
        decision_ref = str(decision.get("decision_id") or "")
        key = _property_key(decision)
        current = latest.get(key)
        current_ref = str((current or {}).get("decision_id") or "")
        selection = property_selection_by_key.get(key)
        if decision_ref in superseded_by:
            status = "superseded"
            reason = "superseded_by_later_human_decision"
            selected_ref = None
            target_ref = decision.get("target_resolution_candidate_ref")
        elif current_ref and current_ref != decision_ref:
            status = "not_current"
            reason = "later_active_decision_for_property"
            selected_ref = None
            target_ref = decision.get("target_resolution_candidate_ref")
        elif decision_ref in active_results:
            application = active_results[decision_ref]
            status = str(application.get("application_status") or "not_applied")
            reason = str(application.get("reason_code") or "unspecified")
            selected_ref = application.get("selected_assertion_ref")
            target_ref = application.get("target_resolution_candidate_ref")
        else:
            status = "not_applied"
            reason = "target_resolution_candidate_not_found"
            selected_ref = None
            target_ref = decision.get("target_resolution_candidate_ref")
        record = {
            "schema_version": SCHEMA_VERSION,
            "object_type": "DecisionApplication",
            "decision_application_id": "decision-application:"
            + _digest(decision_ref or _canonical(decision)),
            "decision_ref": decision_ref or None,
            "subject_ref": decision.get("subject_ref"),
            "predicate": decision.get("predicate"),
            "target_resolution_candidate_ref": target_ref,
            "application_status": status,
            "reason_code": reason,
            "selected_assertion_ref": selected_ref,
            "property_selection_ref": (
                (selection or {}).get("property_selection_id")
            ),
            "superseded_by_ref": superseded_by.get(decision_ref),
        }
        record["content_hash"] = _content_hash(record)
        records.append(record)
    return records


def _property_key(item: Mapping[str, Any]) -> tuple[str, str]:
    return (
        str(item.get("subject_ref") or ""),
        str(item.get("predicate") or ""),
    )


def _content_hash(record: Mapping[str, Any]) -> str:
    content = {key: value for key, value in record.items() if key != "content_hash"}
    return hashlib.sha256(_canonical(content).encode("utf-8")).hexdigest()


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _canonical(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


from cdm_ir.core.io import iter_jsonl as _read_jsonl  # noqa: E402（IO 收敛到 core）


def _write_jsonl(path: Path, records: Iterable[Mapping[str, Any]]) -> None:
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        for record in records:
            stream.write(
                json.dumps(record, ensure_ascii=False, separators=(",", ":"))
            )
            stream.write("\n")
    temporary.replace(path)


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    temporary.replace(path)
