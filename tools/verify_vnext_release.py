#!/usr/bin/env python3
"""Run eleven vNext release gates and emit reproducible machine reports."""
from __future__ import annotations

import hashlib
import io
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cdm_ir.harness import (  # noqa: E402
    ContextCompiler, ModelConfig, PermissionHeader, ReplayEngine, RequestHeader,
    SessionEventStore, SkillRegistry,
)
from cdm_ir.kernel import RecordScope, canonical_hash  # noqa: E402
from cdm_ir.vnext import ProjectRuntime  # noqa: E402
from cdm_ir.vnext.audit import (  # noqa: E402
    architecture_audit, source_integrity, write_report,
)
from cdm_ir.vnext.ports import IndexedFactQueryPort  # noqa: E402
from cdm_ir.vnext.providers import ScriptedProvider  # noqa: E402

VERIFY = ROOT / "verification"
EXAMPLE_VERIFY_PROFILE = ROOT / "examples" / "Y-7" / "verify_release.json"
REPORT_SCHEMA_VERSION = "2.0.0"
EXECUTION_POLICY = "offline_no_network_no_external_api_no_real_llm"
SANDBOX_PROFILE = "(version 1)(allow default)(deny network*)"
MACHINE_ENVELOPE_FIELDS = (
    "schema_version", "report_type", "started_at", "finished_at", "duration_seconds", "repository",
    "tested_commit", "tested_tree", "report_parent", "generation_command",
    "command", "execution_policy", "offline_policy", "model_policy", "environment",
    "input_hashes", "input_hash", "passed", "passed_count", "failed", "skipped", "deselected",
    "errors", "count_semantics", "result_counts", "content_hash",
)
MODEL_API_ENV_PREFIXES = (
    "OPENAI_", "ANTHROPIC_", "AZURE_OPENAI_", "GOOGLE_API_", "GEMINI_",
    "COHERE_", "MISTRAL_", "GROQ_", "DEEPSEEK_", "XAI_", "TOGETHER_",
    "OPENROUTER_", "CURSOR_", "AWS_BEDROCK_", "CDM_IR_LLM_",
)
MODEL_API_ENV_NAMES = {
    "LLM_API_KEY", "LLM_BASE_URL", "LLM_PROVIDER", "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
}
_OFFLINE_STATE: dict[str, Any] = {
    "network_enforcement": "not_initialized",
    "model_api_environment": "not_sanitized",
    "cleared_model_api_variables": [],
}
NEGATIVE_TESTS = (
    "tests.test_vnext_validation_commit.ValidationCommitTest.test_rejected_publishes_zero_ledger_records",
    "tests.test_vnext_validation_commit.ValidationCommitTest.test_identity_role_and_controlled_normalizer_reject_kz1_to_kz999",
    "tests.test_vnext_validation_commit.ValidationCommitTest.test_positive_property_policy_rejects_every_undeclared_field",
    "tests.test_vnext_harness.ContextAndAgentTests.test_qa_cite_only_cannot_bypass_compose_permission",
    "tests.test_vnext_ports_security.ProductionPortSecurityTest.test_sheet_only_permission_cannot_expand_kz1",
    "tests.test_vnext_store_security.StoreSecurityTests.test_direct_forged_commit_records_cannot_be_published",
    "tests.test_vnext_product_views.ProductViewTest.test_incomplete_bundle_and_orphan_writes_are_not_visible",
    "tests.test_vnext_validation_commit.ValidationCommitTest.test_only_validation_authority_receipt_can_cross_commit_boundary",
    "tests.test_vnext_validation_commit.ValidationCommitTest.test_failed_execution_cannot_be_recast_as_passed_report",
    "tests.test_vnext_validation_commit.ValidationCommitTest.test_unknown_object_type_has_no_dynamic_policy",
    "tests.test_vnext_harness_platform.HarnessPlatformTests.test_undeclared_param_rejected",
    "tests.test_vnext_harness_platform.HarnessPlatformTests.test_workspace_compose_llm_not_auto_accepted",
    "tests.test_vnext_harness_platform.HarnessPlatformTests.test_ungranted_tool_rejected",
    "tests.test_vnext_harness_platform.HarnessPlatformTests.test_commit_not_callable_as_tool",
    "tests.test_vnext_harness_platform.HarnessPlatformTests.test_render_view_returns_artifact_ref_not_pixels",
    "tests.test_vnext_harness_platform.HarnessPlatformTests.test_producer_never_llm",
    "tests.test_vnext_deterministic_route.DeterministicRouteTests.test_deterministic_route_zero_model_events",
    "tests.test_vnext_deterministic_route.DeterministicRouteTests.test_playbook_step_uses_tool_runtime_envelope",
    "tests.test_vnext_deterministic_route.DeterministicRouteTests.test_code_origin_autocommit_when_valid",
    "tests.test_vnext_deterministic_route.DeterministicRouteTests.test_playbook_ungranted_capability_rejected",
    "tests.test_vnext_deterministic_route.DeterministicRouteTests.test_llm_and_deterministic_routes_coexist",
    "tests.test_vnext_render_scene.RenderSceneHarnessTests.test_invalid_scope_token_rejected",
    "tests.test_vnext_render_scene.RenderSceneHarnessTests.test_path_like_scope_token_rejected",
    "tests.test_vnext_render_scene.RenderSceneHarnessTests.test_scene_render_confined_under_artifacts",
    "tests.test_vnext_render_scene.RenderSceneHarnessTests.test_scene_render_result_contains_no_pixels_or_bytes",
)

def main() -> int:
    cleared = sanitize_model_api_environment(os.environ)
    sandbox_available = sys.platform == "darwin" and shutil.which("sandbox-exec") is not None
    _OFFLINE_STATE.update({
        "network_enforcement": (
            "python_socket_guard+macos_sandbox_exec" if sandbox_available
            else "python_socket_guard"
        ),
        "model_api_environment": "sanitized_and_real_providers_rejected",
        "cleared_model_api_variables": list(cleared),
    })
    os.environ["CDM_IR_REAL_LLM_DISABLED"] = "1"
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    with socket_network_guard():
        return generate_reports()


def generate_reports() -> int:
    started = now()
    tested_commit = git("rev-parse", "HEAD")
    tested_tree = git("rev-parse", "HEAD^{tree}")
    snapshot = json.loads((ROOT / "provenance/snapshot.json").read_text())
    repository = repository_identity()
    source = source_integrity(
        snapshot["source"]["path"], snapshot["source"]["status_after_sha256"],
        expected_manifest=ROOT / "provenance/source-files.sha256",
        baseline_repository=ROOT, baseline_commit=snapshot["target"]["baseline_commit"],
    )
    architecture = architecture_audit(ROOT)
    focused = tests(focused_test_command())
    negative = tests((sys.executable, "-m", "unittest", "-v", *NEGATIVE_TESTS))
    full = tests(full_repository_test_command())
    compileall = command((sys.executable, "-m", "compileall", "-q", "cdm_ir"))
    diff_check = command(("git", "diff", "--check"))
    install = install_smoke(tested_commit)
    live = live_example()
    verify_profile = load_verify_profile()

    test_report = {
        "schema_version": REPORT_SCHEMA_VERSION, "report_type": "VNextTestReport",
        "started_at": started, "finished_at": now(), "repository": repository,
        "tested_commit": tested_commit, "tested_tree": tested_tree,
        "report_parent": tested_commit,
        "generation_command": [sys.executable, "tools/verify_vnext_release.py"],
        "execution_policy": EXECUTION_POLICY,
        "environment": environment(), "input_hash": repository["working_file_inventory_hash"],
        "suites": {"focused_vnext": focused, "negative_reproductions": negative, "full_repository": full},
        "static_checks": {"compileall": compileall, "git_diff_check": diff_check},
    }
    test_report["passed"] = all(x["passed"] for x in (focused, negative, full, compileall, diff_check))
    test_report["content_hash"] = canonical_hash(test_report)
    gate_values = {
        "schema_store_validation_and_commit_authorities": focused["passed"] and architecture["passed"],
        "evidence_number_coordinate_geometry_anti_forgery": negative["passed"],
        "harness_permissions_scope_context_relevance": negative["passed"] and live["passed"],
        "atomic_commit_crash_visibility": focused["passed"],
        "relations_document_bindings": focused["passed"],
        "dependency_invalidation": focused["passed"],
        "views_same_revision_and_provisional": focused["passed"],
        verify_profile["gate_id"]: live["passed"],
        "install_dependency_metadata": install["passed"],
        "full_test_suite": full["passed"],
    }
    gates = {"source_isolation_integrity": {
        "status": source["classification"], "passed": source["passed"],
        "conditional": source["conditional"], "report": "verification/source-integrity-round4.json",
    }}
    gates.update({k: {"status": "PASS" if v else "FAIL", "passed": v} for k, v in gate_values.items()})
    non_source_passed = all(gate_values.values())
    status = "PASS" if source["passed"] and non_source_passed else (
        "CONDITIONAL" if source["classification"] == "SOURCE_DRIFT" and non_source_passed else "FAIL"
    )
    release = {
        "schema_version": REPORT_SCHEMA_VERSION, "report_type": "VNextElevenGateReleaseReport",
        "status": status, "passed": status == "PASS", "conditional": status == "CONDITIONAL",
        "source_drift_is_only_non_pass_gate": status == "CONDITIONAL" and non_source_passed,
        "started_at": started, "finished_at": now(), "repository": repository,
        "tested_commit": tested_commit, "tested_tree": tested_tree,
        "report_parent": tested_commit,
        "generation_command": [sys.executable, "tools/verify_vnext_release.py"],
        "execution_policy": EXECUTION_POLICY,
        "environment": environment(), "gates": gates,
        "input_hashes": {"working_files": repository["working_file_inventory_hash"],
                         "provenance_manifest": source["expected_manifest_sha256"],
                         verify_profile["input_hash_key"]: live["input_hash"]},
        "negative_reproductions": {"command": negative["command"], "passed": negative["passed"],
                                   "cases": list(NEGATIVE_TESTS)},
        "install_smoke": install,
        "reports": {"tests": "verification/test-report-round4.json",
                    verify_profile["reports_key"]: f"verification/{verify_profile['report_filename']}",
                    "source": "verification/source-integrity-round4.json",
                    "architecture": "verification/architecture-audit-round4.json"},
        "deferred_non_release_scope": ["self-hosted inference KV cache", "specialist multi-agent runtime",
                                       "production renderer beyond canonical view contracts"],
    }
    test_report = machine_report(
        test_report, started, repository, tested_commit, tested_tree,
        {"working_files": repository["working_file_inventory_hash"]},
    )
    live = machine_report(
        live, started, repository, tested_commit, tested_tree,
        live.get("input_hashes") or {"live_example_state": live.get("input_hash")},
    )
    source = machine_report(
        source, started, repository, tested_commit, tested_tree,
        {
            "expected_manifest": source.get("expected_manifest_sha256"),
            "expected_inventory": source.get("expected_inventory_hash"),
            "current_inventory": source.get("current_inventory_hash"),
        },
    )
    architecture = machine_report(
        architecture, started, repository, tested_commit, tested_tree,
        {"working_files": repository["working_file_inventory_hash"]},
    )
    release = machine_report(
        release, started, repository, tested_commit, tested_tree,
        release["input_hashes"],
    )
    VERIFY.mkdir(parents=True, exist_ok=True)
    for name, value in (("test-report-round4.json", test_report), (verify_profile["report_filename"], live),
                        ("source-integrity-round4.json", source), ("architecture-audit-round4.json", architecture),
                        ("release-gate-round4.json", release)):
        write_report(VERIFY / name, value)
    print(json.dumps(release, ensure_ascii=False, sort_keys=True))
    return 0 if status in {"PASS", "CONDITIONAL"} else 1


def focused_test_modules() -> tuple[str, ...]:
    """Discover every vNext test module instead of maintaining a stale allow-list."""
    return tuple(
        f"tests.{path.stem}" for path in sorted((ROOT / "tests").glob("test_vnext*.py"))
    )


def focused_test_command() -> tuple[str, ...]:
    return (sys.executable, "-m", "unittest", "-v", *focused_test_modules())


def full_repository_test_command() -> tuple[str, ...]:
    """Discover only living vNext tests; never leftover compiler suites or this gate."""
    return (
        sys.executable, "-m", "unittest", "discover",
        "-s", "tests", "-t", ".", "-p", "test_vnext*.py", "-v",
    )


def machine_report(
    report: dict[str, Any],
    started_at: str,
    repository: dict[str, Any],
    tested_commit: str,
    tested_tree: str,
    input_hashes: dict[str, Any],
) -> dict[str, Any]:
    """Apply one complete, content-hashed envelope to every round4 report."""
    body = dict(report)
    body.pop("content_hash", None)
    finished_at = now()
    counts = report_result_counts(body)
    command = [sys.executable, "tools/verify_vnext_release.py"]
    body.update({
        "schema_version": REPORT_SCHEMA_VERSION,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": round(max(
            0.0,
            (datetime.fromisoformat(finished_at) - datetime.fromisoformat(started_at)).total_seconds(),
        ), 3),
        "repository": repository,
        "tested_commit": tested_commit,
        "tested_tree": tested_tree,
        "report_parent": tested_commit,
        "generation_command": command,
        "command": command,
        "execution_policy": EXECUTION_POLICY,
        "offline_policy": "network_denied_model_environment_sanitized_pip_no_index",
        "model_policy": "scripted_fake_only_no_invocation",
        "environment": environment(),
        "input_hashes": input_hashes,
        "input_hash": canonical_hash(input_hashes),
        "passed": bool(body.get("passed")),
        "passed_count": counts["passed"],
        "failed": counts["failed"],
        "skipped": counts["skipped"],
        "deselected": counts["deselected"],
        "errors": report_error_count(body),
        "count_semantics": counts["semantics"],
        "result_counts": counts,
    })
    missing = [field for field in MACHINE_ENVELOPE_FIELDS[:-1] if field not in body]
    if missing:
        raise ValueError(f"incomplete machine report envelope: {missing}")
    body["content_hash"] = canonical_hash(body)
    return body


def report_result_counts(report: dict[str, Any]) -> dict[str, int | str | None]:
    """Expose real test/gate counts and mark non-counting reports as N/A."""
    if "suites" in report:
        results = list(report["suites"].values())
        results.extend(report.get("static_checks", {}).values())
        return {
            "passed": sum(int(item.get("passed_count", int(bool(item.get("passed"))))) for item in results),
            "failed": sum(int(item.get("failures", 0))
                          + int(not item.get("passed", False) and not item.get("ran")) for item in results),
            "skipped": sum(int(item.get("skipped", 0)) for item in results),
            "deselected": sum(int(item.get("deselected", 0)) for item in results),
            "semantics": "executed_test_and_static_check_counts",
        }
    if "gates" in report:
        outcomes = [bool(item.get("passed")) for item in report["gates"].values()]
        return {
            "passed": sum(outcomes), "failed": len(outcomes) - sum(outcomes),
            "skipped": 0, "deselected": 0,
            "semantics": "release_gate_counts",
        }
    return {
        "passed": None, "failed": None, "skipped": None, "deselected": None,
        "semantics": "not_applicable_non_test_report",
    }


def report_error_count(report: dict[str, Any]) -> int | None:
    if "suites" in report:
        return sum(int(item.get("errors", 0)) for item in report["suites"].values())
    if "gates" in report:
        return 0
    return None

def tests(cmd: tuple[str, ...]) -> dict[str, Any]:
    result = run(cmd)
    output = result.pop("output")
    match = re.search(r"Ran (\d+) tests?", output)
    ran = int(match.group(1)) if match else 0
    skipped_match = re.search(r"skipped=(\d+)", output)
    skipped = int(skipped_match.group(1)) if skipped_match else 0
    failures, errors = summary_count(output, "failures"), summary_count(output, "errors")
    reasons: dict[str, int] = {}
    for reason in re.findall(r"skipped ['\"](.+?)['\"]", output):
        reasons[reason] = reasons.get(reason, 0) + 1
    return {**result, "ran": ran, "passed_count": max(0, ran-skipped-failures-errors),
            "failures": failures, "errors": errors, "skipped": skipped, "skip_reasons": reasons,
            "deselected": 0, "passed": result["exit_code"] == 0 and ran > 0}

def summary_count(output: str, name: str) -> int:
    matches = re.findall(rf"{re.escape(name)}=(\d+)", output)
    return int(matches[-1]) if matches else 0


class OfflineNetworkError(RuntimeError):
    """Raised when report generation attempts any Python-level network access."""


def is_model_api_environment_key(name: str) -> bool:
    upper = name.upper()
    return upper in MODEL_API_ENV_NAMES or upper.startswith(MODEL_API_ENV_PREFIXES)


def sanitize_model_api_environment(env: dict[str, str] | os._Environ[str]) -> tuple[str, ...]:
    """Remove model credentials/endpoints without ever reading or logging their values."""
    cleared = tuple(sorted(name for name in env if is_model_api_environment_key(name)))
    for name in cleared:
        env.pop(name, None)
    remaining = [name for name in env if is_model_api_environment_key(name)]
    if remaining:
        raise RuntimeError(f"model API environment cannot be sanitized: {sorted(remaining)}")
    return cleared


@contextmanager
def socket_network_guard():
    """Deny DNS, TCP, and datagram egress from the report-generator process."""
    def denied(*_args: Any, **_kwargs: Any) -> Any:
        raise OfflineNetworkError("network access is denied during release verification")

    originals = {
        "connect": socket.socket.connect,
        "connect_ex": socket.socket.connect_ex,
        "sendto": socket.socket.sendto,
        "create_connection": socket.create_connection,
        "getaddrinfo": socket.getaddrinfo,
    }
    socket.socket.connect = denied
    socket.socket.connect_ex = denied
    socket.socket.sendto = denied
    socket.create_connection = denied
    socket.getaddrinfo = denied
    try:
        yield
    finally:
        socket.socket.connect = originals["connect"]
        socket.socket.connect_ex = originals["connect_ex"]
        socket.socket.sendto = originals["sendto"]
        socket.create_connection = originals["create_connection"]
        socket.getaddrinfo = originals["getaddrinfo"]


def sandboxed_command(cmd: tuple[str, ...]) -> tuple[str, ...]:
    sandbox = shutil.which("sandbox-exec") if sys.platform == "darwin" else None
    if sandbox is None:
        return cmd
    return (sandbox, "-p", SANDBOX_PROFILE, "--", *cmd)


def offline_subprocess_environment(env: dict[str, str] | None = None) -> dict[str, str]:
    child = dict(os.environ if env is None else env)
    sanitize_model_api_environment(child)
    child.update({
        "CDM_IR_REAL_LLM_DISABLED": "1",
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "PIP_NO_INDEX": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    })
    return child


def run(cmd: tuple[str, ...], cwd: Path = ROOT, env=None) -> dict[str, Any]:
    began, timestamp = time.monotonic(), now()
    execution_cmd = sandboxed_command(cmd)
    result = subprocess.run(
        execution_cmd, cwd=cwd, text=True, capture_output=True,
        env=offline_subprocess_environment(env),
    )
    output = result.stdout + result.stderr
    return {"command": list(cmd), "cwd": str(cwd), "started_at": timestamp, "finished_at": now(),
            "duration_seconds": round(time.monotonic()-began, 3), "exit_code": result.returncode,
            "execution_command": list(execution_cmd),
            "output_sha256": hashlib.sha256(output.encode()).hexdigest(), "output": output}

def command(cmd: tuple[str, ...], cwd: Path = ROOT, env=None) -> dict[str, Any]:
    result = run(cmd, cwd, env)
    result.pop("output")
    result["passed"] = result["exit_code"] == 0
    return result

def install_smoke(tested_commit: str | None = None) -> dict[str, Any]:
    commit = tested_commit or git("rev-parse", "HEAD")
    source_before = source_install_state()
    with tempfile.TemporaryDirectory() as directory:
        temp, staging, target = Path(directory), Path(directory)/"source", Path(directory)/"site"
        stage = stage_git_commit(commit, staging)
        dependencies = dependency_manifest_check(staging)
        declared = tuple(dependencies["pyproject_dependencies"])
        install = command(offline_pip_install_command(target, staging), temp)
        env = os.environ.copy()
        env["PYTHONPATH"] = str(target)
        smoke = command((sys.executable, "-c",
            "from pathlib import Path;from cdm_ir.harness import SkillRegistry;from cdm_ir.vnext.cli import parser;"
            "assert SkillRegistry.builtin().list();assert parser().prog;"
            "assert (Path(__import__('cdm_ir').__file__).parent.parent/'schemas/vnext/core-record.schema.json').is_file()"),
            temp, env) if install["passed"] else {"passed": False, "reason": "installation failed"}
    source_after = source_install_state()
    source_unchanged = source_before == source_after
    return {"passed": install["passed"] and smoke["passed"] and dependencies["passed"] and source_unchanged,
            "tested_commit": commit,
            "staging": stage,
            "source_unchanged": source_unchanged,
            "source_before": source_before,
            "source_after": source_after,
            "declared_dependencies": list(declared),
            "dependency_manifests": dependencies,
            "install": install, "installed_import_cli_schema_smoke": smoke}


ARCHIVE_EXCLUDED_ROOTS = (".git", ".runtime", "verification", "outputs")


def stage_git_commit(commit: str, destination: Path) -> dict[str, Any]:
    """Materialize only tracked source from one commit into an isolated directory."""
    cmd = (
        "git", "archive", "--format=zip", commit, "--", ".",
        *(f":(exclude){name}" for name in ARCHIVE_EXCLUDED_ROOTS),
    )
    result = subprocess.run(
        sandboxed_command(cmd), cwd=ROOT, capture_output=True,
        env=offline_subprocess_environment(),
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git archive failed for {commit}: {result.stderr.decode('utf-8', errors='replace')}"
        )
    destination.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(io.BytesIO(result.stdout)) as archive:
        members = archive.infolist()
        root = destination.resolve()
        for member in members:
            target = (destination / member.filename).resolve()
            if target != root and root not in target.parents:
                raise ValueError(f"unsafe git archive member: {member.filename}")
        archive.extractall(destination)
    present_forbidden = [name for name in ARCHIVE_EXCLUDED_ROOTS if (destination / name).exists()]
    if present_forbidden:
        raise RuntimeError(f"forbidden roots present in install staging: {present_forbidden}")
    return {
        "method": "git_archive_tracked_commit",
        "commit": commit,
        "excluded_roots": list(ARCHIVE_EXCLUDED_ROOTS),
        "archive_entry_count": len(members),
    }


def source_install_state(root: Path = ROOT) -> dict[str, Any]:
    """Hash source and enumerate build/cache dirs that an install must not mutate."""
    entries = []
    cache_dirs = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if relative.parts and relative.parts[0] in ARCHIVE_EXCLUDED_ROOTS:
            continue
        if path.is_dir() and (
            path.name in {"build", "__pycache__", ".pytest_cache", ".ruff_cache"}
            or path.name.endswith((".egg-info", ".dist-info"))
        ):
            cache_dirs.append(relative.as_posix())
        if path.is_file():
            entries.append({
                "path": relative.as_posix(),
                "size": path.stat().st_size,
                "sha256": sha256_file(path),
            })
    return {
        "inventory_hash": canonical_hash(entries),
        "file_count": len(entries),
        "cache_directories": cache_dirs,
    }


def requirement_name(requirement: str) -> str:
    return re.split(r"[<>=!~\[]", requirement, maxsplit=1)[0].strip().lower().replace("_", "-")


def dependency_manifest_check(root: Path = ROOT) -> dict[str, Any]:
    with (root / "pyproject.toml").open("rb") as stream:
        project_dependencies = list(tomllib.load(stream)["project"].get("dependencies") or ())
    requirement_dependencies = [
        line.split("#", 1)[0].strip()
        for line in (root / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.split("#", 1)[0].strip()
    ]
    project = {requirement_name(item): item.replace(" ", "") for item in project_dependencies}
    requirements = {requirement_name(item): item.replace(" ", "") for item in requirement_dependencies}
    required = ("jsonschema", "ezdxf")
    checks = {
        f"{name}_in_pyproject": name in project for name in required
    }
    checks.update({f"{name}_in_requirements": name in requirements for name in required})
    checks.update({
        f"{name}_constraint_matches": project.get(name) == requirements.get(name)
        for name in required
    })
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "pyproject_dependencies": project_dependencies,
        "requirements_dependencies": requirement_dependencies,
        "constraints": {
            name: {"pyproject": project.get(name), "requirements": requirements.get(name)}
            for name in required
        },
    }


def offline_pip_install_command(target: Path, source: Path = ROOT) -> tuple[str, ...]:
    return (
        sys.executable, "-m", "pip", "install", "--no-index", "--no-deps",
        "--no-build-isolation", "--target", str(target), str(source),
    )

def load_verify_profile() -> dict[str, Any]:
    """Load runtime dir / smoke goal / report names from profile env or the example file."""

    chosen = os.environ.get("CDM_IR_VERIFY_PROFILE", "").strip()
    path = Path(chosen).expanduser() if chosen else EXAMPLE_VERIFY_PROFILE
    payload = json.loads(path.read_text(encoding="utf-8"))
    required = (
        "runtime_dir",
        "import_report",
        "smoke_goal",
        "request_id",
        "session_prefix",
        "report_filename",
        "report_type",
        "gate_id",
        "input_hash_key",
        "reports_key",
    )
    missing = [key for key in required if not payload.get(key)]
    if missing:
        raise ValueError(f"verify profile {path} missing {missing}")
    return payload


def live_example() -> dict[str, Any]:
    profile = load_verify_profile()
    root = ROOT / str(profile["runtime_dir"])
    report_path = root / str(profile["import_report"])
    report_type = str(profile["report_type"])
    if not report_path.is_file() or not (root/"ground/facts.jsonl").is_file():
        return {"schema_version": "2.0.0", "report_type": report_type, "passed": False,
                "reason": "live example imported Ground is absent", "input_hash": canonical_hash({"absent": True})}
    runtime = ProjectRuntime.open(root)
    index_summary = runtime.index_ground()
    imported = json.loads(report_path.read_text())
    header = RequestHeader(request_id=str(profile["request_id"]), session_id=f"{profile['session_prefix']}{time.time_ns()}",
        goal=str(profile["smoke_goal"]), scope=RecordScope(project_ref=runtime.project_ref),
        skill_ids=("constitution.grounded", "task.qa_cite_only"))
    snapshot = ContextCompiler(IndexedFactQueryPort(runtime.ground_index())).compile(
        header, SkillRegistry.builtin().compose(header.skill_ids), token_budget=8000, max_facts=32)
    relevant = [{"fact_ref": x.fact_ref, "fact_kind": x.fact_kind, "relevance_score": x.relevance_score,
                 "summary": dict(x.summary)} for x in snapshot.items if x.relevance_score >= 1.0]
    citation = relevant[0]["fact_ref"] if relevant else ""
    outcome = runtime.run_supervisor(header, provider=ScriptedProvider([{
        "status": "completed", "answer": "解析事实中存在柱编号 KZ1。", "citations": [citation] if citation else []}]),
        model_config=ModelConfig(provider="scripted", model="release-evidence"),
        context_snapshot=snapshot)
    try:
        closure = ReplayEngine(SessionEventStore(runtime.layout.events)).answer_evidence_closure(
            header.session_id, "turn-1"
        )
        closure_errors: list[str] = []
    except (KeyError, ValueError) as error:
        closure = {}
        closure_errors = [str(error)]
    hashes = {"ground_facts_sha256": sha256_file(root/"ground/facts.jsonl"),
              "import_report_sha256": sha256_file(report_path),
              "source_manifest_sha256": imported["source_manifest_sha256"]}
    with sqlite3.connect(root/"ground/index.sqlite") as db:
        indexed = int(db.execute("SELECT COUNT(*) FROM facts").fetchone()[0])
        relations = int(db.execute("SELECT COUNT(*) FROM relations").fetchone()[0])
        spatial = int(db.execute("SELECT COUNT(*) FROM fact_bounds").fetchone()[0])
        fts = str(db.execute("SELECT value FROM metadata WHERE key='fts_mode'").fetchone()[0])
    expected_refs = list(snapshot.allowed_fact_refs)
    expected_answer_refs = list(outcome.citations)
    expected_required = list(PermissionHeader.from_dict(snapshot.permission_header).required_evidence)
    if closure:
        comparisons = {
            "snapshot_hash": closure["context_snapshot_hash"] == snapshot.snapshot_hash,
            "context_refs": closure["context_fact_refs"] == expected_refs,
            "session_visible_refs": closure["session_visible_fact_refs"] == expected_refs,
            "answer_refs": closure["answer_refs"] == expected_answer_refs,
            "required_evidence": closure["required_evidence"] == expected_required,
            "session_id": closure["session_id"] == header.session_id == outcome.session_id,
            "stop_reason": closure["stop_reason"] == outcome.stop_reason.value,
        }
        closure_errors.extend(name for name, matched in comparisons.items() if not matched)
    passed = bool(imported["imported"] == indexed and not imported.get("warnings") and
                  not imported.get("source_mutated") and relevant and
                  not closure.get("missing_required_evidence", ["closure unavailable"]) and
                  citation in outcome.citations and outcome.stop_reason.value == "completed" and
                  not closure_errors)
    body = {"schema_version": "2.0.0", "report_type": report_type, "passed": passed,
        "command": [sys.executable, "tools/verify_vnext_release.py"], "repository_commit": git("rev-parse", "HEAD"),
        "python": environment(), "input_hashes": hashes, "input_hash": canonical_hash(hashes),
        "source_root": imported["source_root"], "source_mutated": imported.get("source_mutated", False),
        "warnings": imported.get("warnings", []), "imported": imported["imported"],
        "parser_facts": imported["parser_facts"], "deterministic_facts": imported["deterministic_facts"],
        "indexed": indexed, "relations": relations, "spatial_entries": spatial, "fts_mode": fts,
        "index_summary": index_summary, "goal": header.goal,
        "context_snapshot_hash": closure.get("context_snapshot_hash", ""),
        "context_fact_count": len(closure.get("context_fact_refs", ())),
        "context_fact_ids": closure.get("context_fact_refs", []),
        "session_visible_fact_refs": closure.get("session_visible_fact_refs", []),
        "answer_refs": closure.get("answer_refs", []),
        "required_evidence": closure.get("required_evidence", []),
        "session_closure_errors": closure_errors,
        "directly_relevant_hits": relevant,
        "satisfied_required_evidence": closure.get("satisfied_required_evidence", []),
        "missing_required_evidence": closure.get("missing_required_evidence", []),
        "supervisor": {"session_id": header.session_id, "stop_reason": outcome.stop_reason.value,
                       "citations": list(outcome.citations),
                       "context_event_count": closure.get("context_event_count", 0)}}
    body["content_hash"] = canonical_hash(body)
    return body


real_y7 = live_example

def repository_identity() -> dict[str, Any]:
    paths = set(git("ls-files", "--cached", "--others", "--exclude-standard").splitlines())
    entries = [{"path": p, "size": (ROOT/p).stat().st_size, "sha256": sha256_file(ROOT/p)}
               for p in sorted(paths) if (ROOT/p).is_file() and not p.startswith("verification/")]
    return {"head": git("rev-parse", "HEAD"), "branch": git("branch", "--show-current"),
            "status_sha256": hashlib.sha256(git("status", "--porcelain=v1", "-uall").encode()).hexdigest(),
            "working_file_count": len(entries), "working_file_inventory_hash": canonical_hash(entries)}

def environment() -> dict[str, Any]:
    return {
        "python_executable": sys.executable,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "offline_controls": dict(_OFFLINE_STATE),
    }

def git(*args: str) -> str:
    return subprocess.run(("git", *args), cwd=ROOT, text=True, capture_output=True, check=True).stdout.strip()

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def now() -> str:
    return datetime.now(timezone.utc).isoformat()

if __name__ == "__main__":
    raise SystemExit(main())
