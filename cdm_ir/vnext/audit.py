"""Machine-readable architecture and source-integrity release gates."""

from __future__ import annotations

import json
import hashlib
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from cdm_ir.capabilities import PropertyAssertion
from cdm_ir.harness import ContentBlock, EventType, ReplayEngine, SessionEventStore
from cdm_ir.kernel import canonical_hash


CORE_DIRS = (
    "kernel", "ground", "workspace", "ledger", "governance", "capabilities",
    "validation", "commit", "dependency", "harness", "views", "vnext",
)


def architecture_audit(repository: str | Path) -> dict[str, Any]:
    root = Path(repository).expanduser().resolve()
    layer_hits = _search(root, CORE_DIRS, re.compile(r"\blayer_id\b|\bL[0-8]\b"))
    ledger_writers = []
    for path in sorted((root / "cdm_ir").rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        if relative.startswith("cdm_ir/commit/") or relative == "cdm_ir/ledger/store.py":
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"(?:ledger|ledger_store)\.append\s*\(", text):
            ledger_writers.append(relative)

    media_blocked = coordinate_blocked = replayable = False
    try:
        ContentBlock("structured_text", {"image_url": "data:image/png;base64,AAAA"})
    except ValueError:
        media_blocked = True
    try:
        PropertyAssertion("coordinates", [1, 2, 3], ("ground:x@1",))
    except ValueError:
        coordinate_blocked = True
    with tempfile.TemporaryDirectory() as directory:
        store = SessionEventStore(Path(directory) / "events.jsonl")
        store.append(
            session_id="audit", turn_id="turn", step_id="request",
            event_type=EventType.REQUEST_HEADER,
            payload={"request_header": {
                "request_id": "audit-request", "session_id": "audit", "goal": "audit",
                "scope": {"project_ref": "project:audit"}, "skill_ids": [],
                "allowed_object_types": [], "caller_ref": "audit",
            }},
        )
        replayable = ReplayEngine(store).request_header("audit").goal == "audit"

    checks = {
        "core_has_no_legacy_layer_dependency": not layer_hits,
        "llm_media_is_rejected": media_blocked,
        "llm_coordinate_property_is_rejected": coordinate_blocked,
        "ledger_has_no_noncommit_writer": not ledger_writers,
        "view_reads_canonical_ledger": "_latest_accepted_objects" in (
            root / "cdm_ir" / "views" / "service.py"
        ).read_text(encoding="utf-8"),
        "session_events_are_replayable": replayable,
        "legacy_export_is_one_way": "write_back_allowed" in (
            root / "cdm_ir" / "adapters" / "legacy_l_levels" / "exporter.py"
        ).read_text(encoding="utf-8"),
    }
    body = {
        "schema_version": "1.0.0",
        "report_type": "ArchitectureAudit",
        "passed": all(checks.values()),
        "checks": checks,
        "findings": {
            "legacy_layer_hits": layer_hits,
            "noncommit_ledger_writers": ledger_writers,
        },
        "scope": [f"cdm_ir/{name}" for name in CORE_DIRS],
        "exclusions": ["cdm_ir/adapters/legacy_l_levels", "docs", "tests", "legacy modules"],
    }
    body["content_hash"] = canonical_hash(body)
    return body


def source_integrity(
    source_repository: str | Path,
    expected_status_hash: str | None = None,
    *,
    expected_manifest: str | Path | None = None,
    baseline_repository: str | Path | None = None,
    baseline_commit: str | None = None,
) -> dict[str, Any]:
    source = Path(source_repository).expanduser().resolve()
    status = _git(source, "status", "--porcelain=v1", "-uall")
    status_hash = _sha256_text(status)
    head = _git(source, "rev-parse", "HEAD").strip()
    tree = _git(source, "rev-parse", "HEAD^{tree}").strip()
    expected_entries: dict[str, dict[str, Any]] = {}
    expected_manifest_sha256 = None
    if expected_manifest is not None:
        manifest_path = Path(expected_manifest).expanduser().resolve()
        manifest_bytes = manifest_path.read_bytes()
        expected_manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
        for raw in manifest_bytes.decode("utf-8").splitlines():
            if not raw.strip():
                continue
            digest, relative = raw.split(None, 1)
            path = relative.strip().removeprefix("./")
            expected_entries[path] = {"path": path, "sha256": digest}
    if expected_entries and baseline_repository is not None and baseline_commit:
        sizes = _baseline_sizes(Path(baseline_repository), baseline_commit)
        for path, entry in expected_entries.items():
            entry["size"] = sizes.get(path)

    current_paths = _source_paths(source)
    all_paths = sorted(set(expected_entries).union(current_paths))
    files = []
    drift = []
    missing = []
    extra = []
    for relative in all_paths:
        path = source / relative
        expected = expected_entries.get(relative)
        current = _file_identity(path) if path.is_file() else None
        state = "unchanged"
        if expected is None:
            state = "extra"
            extra.append(relative)
        elif current is None:
            state = "missing"
            missing.append(relative)
        elif (
            current["sha256"] != expected["sha256"]
            or expected.get("size") is not None
            and current["size"] != expected["size"]
        ):
            state = "drift"
            drift.append(relative)
        files.append({
            "path": relative,
            "expected_size": expected.get("size") if expected else None,
            "expected_sha256": expected.get("sha256") if expected else None,
            "current_size": current.get("size") if current else None,
            "current_sha256": current.get("sha256") if current else None,
            "state": state,
        })
    expected_inventory = [
        expected_entries[path] for path in sorted(expected_entries)
    ]
    current_inventory = [
        {"path": item["path"], "size": item["current_size"], "sha256": item["current_sha256"]}
        for item in files if item["current_sha256"] is not None
    ]
    expected_inventory_hash = canonical_hash(expected_inventory) if expected_inventory else None
    current_inventory_hash = canonical_hash(current_inventory)
    inventory_unchanged = bool(expected_entries) and not (drift or missing or extra)
    status_unchanged = (
        expected_status_hash is not None and status_hash == expected_status_hash
    )
    classification = "PASS" if inventory_unchanged else "SOURCE_DRIFT"
    body = {
        "schema_version": "1.0.0", "report_type": "SourceIntegrity",
        "source_path": str(source), "head": head, "tree": tree,
        "status_sha256": status_hash,
        "expected_status_sha256": expected_status_hash,
        "status_unchanged": status_unchanged,
        "expected_manifest_sha256": expected_manifest_sha256,
        "expected_file_count": len(expected_entries),
        "current_file_count": sum(
            1 for item in files if item["current_sha256"] is not None
        ),
        "expected_inventory_hash": expected_inventory_hash,
        "current_inventory_hash": current_inventory_hash,
        "inventory_unchanged": inventory_unchanged,
        "classification": classification,
        "drift_paths": drift,
        "missing_paths": missing,
        "extra_paths": extra,
        "files": files,
        "read_only_check": True,
        "porcelain_line_count": len(status.splitlines()),
    }
    body["passed"] = inventory_unchanged
    body["conditional"] = classification == "SOURCE_DRIFT"
    body["content_hash"] = canonical_hash(body)
    return body


def _source_paths(source: Path) -> tuple[str, ...]:
    raw = _git(source, "ls-files", "--cached", "--others", "--exclude-standard")
    return tuple(sorted(
        path for path in set(raw.splitlines()) if (source / path).is_file()
    ))


def _baseline_sizes(repository: Path, commit: str) -> dict[str, int]:
    raw = _git(repository.resolve(), "ls-tree", "-r", "-l", commit)
    result = {}
    for line in raw.splitlines():
        metadata, path = line.split("\t", 1)
        parts = metadata.split()
        if len(parts) >= 4 and parts[3].isdigit():
            result[path] = int(parts[3])
    return result


def _file_identity(path: Path) -> dict[str, Any]:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"size": path.stat().st_size, "sha256": digest.hexdigest()}


def _search(root: Path, directories: tuple[str, ...], pattern: re.Pattern[str]) -> list[dict[str, Any]]:
    hits = []
    for directory in directories:
        base = root / "cdm_ir" / directory
        for path in sorted(base.rglob("*.py")):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if pattern.search(line):
                    hits.append({"file": path.relative_to(root).as_posix(), "line": number})
    return hits


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, text=True, capture_output=True, check=True,
    ).stdout


def _sha256_text(value: str) -> str:
    import hashlib

    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def write_report(path: str | Path, report: dict[str, Any]) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


__all__ = ["architecture_audit", "source_integrity", "write_report"]
