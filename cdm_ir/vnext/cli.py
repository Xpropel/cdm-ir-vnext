"""Structured JSON CLI for the unified vNext application layer."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from cdm_ir.adapters.legacy_l_levels import LegacyCompatibilityExporter
from cdm_ir.governance import Issue
from cdm_ir.dependency import Change
from cdm_ir.harness import ModelConfig, ReplayEngine, RequestHeader, SessionEventStore
from cdm_ir.kernel import RecordScope
from cdm_ir.usecases import generate_closure_summary

from .audit import architecture_audit, source_integrity, write_report
from .providers import ScriptedProvider
from .runtime import ProjectRuntime


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="python -m cdm_ir.vnext")
    commands = root.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--project", type=Path, required=True)
    init.add_argument("--project-ref", required=True)
    for name in ("import-ground", "import-legacy", "import-building-model"):
        item = commands.add_parser(name)
        item.add_argument("--project", type=Path, required=True)
        item.add_argument("--source", type=Path, required=True)
    index = commands.add_parser("index")
    index.add_argument("--project", type=Path, required=True)
    capabilities = commands.add_parser("capabilities")
    capabilities.add_argument("--project", type=Path, required=True)
    for name in ("run-closure", "demo"):
        item = commands.add_parser(name)
        item.add_argument("--project", type=Path, required=True)
    run = commands.add_parser("run")
    run.add_argument("--project", type=Path, required=True)
    run.add_argument("--goal", required=True)
    run.add_argument("--session-id", required=True)
    run.add_argument("--discipline")
    run.add_argument("--drawing-ref")
    run.add_argument("--sheet-ref")
    run.add_argument("--skill", action="append", required=True)
    run.add_argument("--object-type", action="append", default=[])
    run.add_argument("--script", type=Path)
    query = commands.add_parser("query")
    query.add_argument("--project", type=Path, required=True)
    query.add_argument("--text")
    query.add_argument("--limit", type=int, default=20)
    obj = commands.add_parser("object")
    obj.add_argument("--project", type=Path, required=True)
    obj.add_argument("--stable-key")
    evidence = commands.add_parser("evidence")
    evidence.add_argument("--project", type=Path, required=True)
    evidence.add_argument("--ref", required=True)
    conflicts = commands.add_parser("conflicts")
    conflicts.add_argument("--project", type=Path, required=True)
    export = commands.add_parser("export-legacy")
    export.add_argument("--project", type=Path, required=True)
    export.add_argument("--destination", type=Path, required=True)
    audit = commands.add_parser("audit")
    audit.add_argument("--repository", type=Path, default=Path.cwd())
    audit.add_argument("--output", type=Path)
    audit.add_argument("--source-project", type=Path)
    audit.add_argument("--expected-source-status-sha256")
    replay = commands.add_parser("replay")
    replay.add_argument("--project", type=Path, required=True)
    replay.add_argument("--session-id", required=True)
    replay.add_argument("--step-id")
    invalidate = commands.add_parser("invalidate")
    invalidate.add_argument("--project", type=Path, required=True)
    invalidate.add_argument("--kind", required=True)
    invalidate.add_argument("--ref", action="append", required=True)
    consumers = commands.add_parser("dependency-consumers")
    consumers.add_argument("--project", type=Path, required=True)
    consumers.add_argument("--ref", required=True)
    commands.add_parser("list-playbooks")
    run_playbook = commands.add_parser("run-playbook")
    run_playbook.add_argument("--project", type=Path, required=True)
    run_playbook.add_argument("--playbook", required=True)
    run_playbook.add_argument("--session-id")
    run_playbook.add_argument("--skill", action="append")
    run_playbook.add_argument("--object-type", action="append", default=[])
    run_playbook.add_argument("--discipline")
    run_playbook.add_argument("--drawing-ref")
    run_playbook.add_argument("--sheet-ref")
    intake = commands.add_parser("intake")
    intake.add_argument("--project", type=Path, required=True)
    intake.add_argument("--outputs", type=Path)
    digest = commands.add_parser("digest")
    digest.add_argument("--project", type=Path, required=True)
    inbox = commands.add_parser("inbox-add")
    inbox.add_argument("--project", type=Path, required=True)
    inbox.add_argument("--file", type=Path, required=True)
    inbox.add_argument("--kind")
    inbox.add_argument("--title")
    inbox.add_argument("--notes")
    metrics = commands.add_parser("llm-metrics")
    metrics.add_argument("--project", type=Path, required=True)
    return root


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        payload = _dispatch(args)
        _emit({"ok": True, "command": args.command, "result": payload})
        return 0
    except (ValueError, FileNotFoundError, KeyError, PermissionError) as error:
        _emit({
            "ok": False, "command": args.command,
            "error": {"type": type(error).__name__, "message": str(error)},
        }, stream=sys.stderr)
        return 2
    except Exception as error:
        _emit({
            "ok": False, "command": args.command,
            "error": {"type": type(error).__name__, "message": str(error)},
        }, stream=sys.stderr)
        return 3


def _dispatch(args: argparse.Namespace) -> Any:
    if args.command == "init":
        runtime = ProjectRuntime.initialize(args.project, args.project_ref)
        return {"project": str(runtime.layout.root), "manifest": runtime.layout.project_ref()}
    if args.command in {"import-ground", "import-legacy"}:
        return ProjectRuntime.open(args.project).import_ground(args.source)
    if args.command == "import-building-model":
        return ProjectRuntime.open(args.project).import_building_model(args.source)
    if args.command == "index":
        return ProjectRuntime.open(args.project).index_ground()
    if args.command == "capabilities":
        registry = ProjectRuntime.open(args.project).capability_registry()
        return [
            {
                "id": spec.capability_id,
                "version": spec.version,
                "category": spec.category,
                "read_only": spec.read_only,
                "deterministic": spec.deterministic,
                "risk": spec.risk,
                "purpose": spec.purpose,
                "enabled": registry.is_enabled(spec.capability_id),
            }
            for spec in registry.catalog()
        ]
    if args.command in {"run-closure", "demo"}:
        return generate_closure_summary(args.project)
    if args.command == "run":
        runtime = ProjectRuntime.open(args.project)
        scope = RecordScope(
            project_ref=runtime.project_ref, drawing_ref=args.drawing_ref,
            sheet_ref=args.sheet_ref, discipline=args.discipline,
        )
        header = RequestHeader(
            request_id=f"request:{args.session_id}", session_id=args.session_id,
            goal=args.goal, scope=scope, skill_ids=tuple(args.skill),
            allowed_object_types=tuple(args.object_type),
        )
        if args.script:
            raw = json.loads(args.script.read_text(encoding="utf-8"))
            responses = raw if isinstance(raw, list) else [raw]
            provider = ScriptedProvider(responses)
            config = ModelConfig(provider="scripted", model="scripted")
        else:
            from .live_provider import provider_from_env
            live = provider_from_env()
            if live is not None:
                provider = live
                config = ModelConfig(
                    provider=live.provider_id,
                    model=live.model,
                    timeout_seconds=max(float(live.timeout_seconds), 1.0),
                )
            else:
                provider = ScriptedProvider([{
                    "status": "unknown", "answer": "未配置模型供应商，保持 unknown。",
                    "citations": [],
                }])
                config = ModelConfig(provider="scripted", model="offline-fail-closed")
        result = runtime.run_supervisor(header, provider=provider, model_config=config)
        return {
            "session_id": result.session_id, "stop_reason": result.stop_reason.value,
            "answer": result.answer, "citations": list(result.citations),
            "committed_refs": list(result.committed_refs), "draft": result.draft,
        }
    if args.command == "query":
        index = ProjectRuntime.open(args.project).ground_index()
        return index.search(args.text, limit=args.limit) if args.text else index.query(limit=args.limit)
    if args.command == "object":
        views = ProjectRuntime.open(args.project).views
        if args.stable_key:
            return views.get_object(args.stable_key).to_dict()
        return [item.to_dict() for item in views.browse_objects()]
    if args.command == "evidence":
        return ProjectRuntime.open(args.project).views.evidence(args.ref)
    if args.command == "conflicts":
        runtime = ProjectRuntime.open(args.project)
        return [
            item.to_record() for item in runtime.governance.iter_records()
            if isinstance(item, Issue)
        ]
    if args.command == "export-legacy":
        runtime = ProjectRuntime.open(args.project)
        report = LegacyCompatibilityExporter().export(
            args.destination, ground_streams=(runtime.layout.ground,),
            workspace_streams=(runtime.layout.workspace,), ledger_streams=(runtime.layout.ledger,),
            governance_streams=(runtime.layout.governance,),
        )
        return report.to_record()
    if args.command == "audit":
        report = architecture_audit(args.repository)
        if args.source_project:
            if not args.expected_source_status_sha256:
                raise ValueError("--source-project requires --expected-source-status-sha256")
            report["source_integrity"] = source_integrity(
                args.source_project, args.expected_source_status_sha256
            )
            report["passed"] = report["passed"] and report["source_integrity"]["passed"]
        if args.output:
            write_report(args.output, report)
        return report
    if args.command == "replay":
        runtime = ProjectRuntime.open(args.project)
        replay = ReplayEngine(SessionEventStore(runtime.layout.events))
        if args.step_id:
            return replay.reconstruct_model_input(args.session_id, args.step_id)
        return {
            "request_header": replay.request_header(args.session_id).to_dict(),
            "context_snapshot": replay.context_snapshot(args.session_id).to_dict(),
        }
    if args.command == "invalidate":
        return ProjectRuntime.open(args.project).invalidate(
            tuple(Change(args.kind, ref) for ref in args.ref)
        )
    if args.command == "dependency-consumers":
        return ProjectRuntime.open(args.project).dependency_consumers(args.ref)
    if args.command == "list-playbooks":
        from cdm_ir.deterministic import list_playbooks

        return {
            "playbooks": [
                {
                    "id": item.playbook_id,
                    "version": item.version,
                    "title": item.title,
                    "default_skill_ids": list(item.default_skill_ids),
                }
                for item in list_playbooks()
            ]
        }
    if args.command == "run-playbook":
        from datetime import datetime, timezone

        from cdm_ir.deterministic import get as get_playbook

        playbook = get_playbook(args.playbook)
        runtime = ProjectRuntime.open(args.project)
        session_id = args.session_id or (
            f"deterministic:{playbook.playbook_id}:"
            f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        )
        skill_ids = tuple(args.skill) if args.skill else playbook.default_skill_ids
        object_types = (
            tuple(args.object_type) if args.object_type else playbook.allowed_object_types
        )
        header = RequestHeader(
            request_id=f"request:{session_id}",
            session_id=session_id,
            goal=f"Run deterministic playbook {playbook.playbook_id}",
            scope=RecordScope(
                project_ref=runtime.project_ref,
                drawing_ref=args.drawing_ref,
                sheet_ref=args.sheet_ref,
                discipline=args.discipline,
            ),
            skill_ids=skill_ids,
            allowed_object_types=object_types,
            caller_ref="deterministic_runner",
        )
        result = runtime.run_playbook(header, playbook.playbook_id)
        return {
            "session_id": result.session_id,
            "playbook_id": result.playbook_id,
            "stop_reason": result.stop_reason.value,
            "committed_refs": list(result.committed_refs),
            "draft": result.draft,
            "card": result.card,
        }
    if args.command == "intake":
        runtime = ProjectRuntime.open(args.project)
        if args.outputs is not None:
            runtime.set_compiler_outputs_ref(args.outputs)
        result = runtime.run_intake()
        digest = runtime.load_digest() or {}
        return {
            "session_id": result.session_id,
            "playbook_id": result.playbook_id,
            "stop_reason": result.stop_reason.value,
            "sheet_count": int(digest.get("sheet_count") or 0),
            "digest": str(runtime.layout.digest),
        }
    if args.command == "digest":
        runtime = ProjectRuntime.open(args.project)
        return runtime.rebuild_digest()
    if args.command == "inbox-add":
        from .inbox import register_inbox_file

        runtime = ProjectRuntime.open(args.project)
        return register_inbox_file(
            runtime.layout,
            args.file,
            kind=args.kind,
            title=args.title,
            notes=args.notes,
        )
    if args.command == "llm-metrics":
        from .http_provider import aggregate_llm_metrics

        runtime = ProjectRuntime.open(args.project)
        return aggregate_llm_metrics(runtime.layout.root)
    raise ValueError(f"unsupported command: {args.command}")


def _emit(value: Any, *, stream: Any | None = None) -> None:
    target = sys.stdout if stream is None else stream
    target.write(json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
