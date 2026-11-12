"""Probe for the ``structure.sheet_members`` pilot: data pack → real model call through the assist runner →
code verification → drawing-fact JSON, for one or more drawing ids.

    python tools/sheet_members_probe.py --outputs <official outputs> --out <dir> \
        --sheet 6D583:墙柱,墙身 --sheet 582E3:柱 --runs 2 --concurrency 4

Writes per sheet ``<out>/<drawing>/pack.txt``, ``mapping.json`` and per run ``run<k>.answer.json`` (the model's
reply), ``run<k>.facts.json`` (verified members, hints, rejections, provenance, usage) and appends the
runner's audit to ``<out>/audit.jsonl``. Reads the outputs only. The DeepSeek key is resolved inside the
provider (``~/.cdm-ir/credentials.json``); nothing here reads, prints or stores it.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort
from cdm_ir.disciplines.structure.extractors.readers.sheet_members import (
    TASK_ID,
    SheetMembersTask,
    member_facts,
    sheet_members_candidates,
)
from cdm_ir.disciplines.structure.extractors.readers.sheet_pack import build_sheet_pack
from cdm_ir.llm.assist import AssistAuditLog, AssistBudget, AssistConfig, AssistRegistry, ProjectAssistSettings
from cdm_ir.llm.assist.runner import AssistRunner, LLMProviderAdapter, build_assist_prompt
from cdm_ir.vnext.credentials import redact

DEFAULT_MODEL = "deepseek-flash"
_AUDIT_LOCK = threading.Lock()


class _RecordingAdapter(LLMProviderAdapter):
    """Keeps the reply text of each request (the model's JSON answer) in ``sink``."""

    sink: Path | None = None

    def complete(self, request):  # type: ignore[override]
        reply = super().complete(request)
        if self.sink is not None:
            self.sink.write_text(reply.text or "", encoding="utf-8")
        return reply


def run_one(outputs: Path, out: Path, drawing_id: str, categories: list[str], run: int, model: str) -> dict:
    port = CompilerSheetEntityPort(outputs)
    pack = build_sheet_pack(port, drawing_id)
    sheet_dir = out / drawing_id
    sheet_dir.mkdir(parents=True, exist_ok=True)
    (sheet_dir / "pack.txt").write_text(pack.text, encoding="utf-8")
    (sheet_dir / "mapping.json").write_text(json.dumps(pack.mapping(), ensure_ascii=False, indent=1), encoding="utf-8")
    task = SheetMembersTask(categories)
    candidates = sheet_members_candidates(pack, task.categories)
    (sheet_dir / "prompt.txt").write_text(build_assist_prompt(task, task.render_candidates(candidates)), encoding="utf-8")
    registry = AssistRegistry()
    registry.register(task)
    config = AssistConfig(assist_enabled=True, project=ProjectAssistSettings(enabled=True, tasks={TASK_ID: True}))
    provider = _RecordingAdapter.deepseek(model=model)
    provider.sink = sheet_dir / f"run{run}.answer.json"
    audit = AssistAuditLog(out / f"audit-{drawing_id}-run{run}.jsonl", redactor=redact)
    runner = AssistRunner(provider, config=config, registry=registry, cache=None, audit=audit)
    budget = AssistBudget.for_job(task.thinking, planned=1, max_calls=1, max_concurrency=1,
                                  split_allowance=0, split_on_truncation=False)
    started = time.time()
    outcome = runner.run(task, candidates, budget)
    wall = time.time() - started
    facts = member_facts(outcome, pack, task, model=outcome.meta.get("model"))
    counts: dict[str, int] = {}
    for item in outcome.items:
        counts[item.state.value] = counts.get(item.state.value, 0) + 1
    facts["run"] = {
        "run": run,
        "status": str(outcome.status),
        "reason": outcome.meta.get("reason"),
        "errors": outcome.meta.get("errors"),
        "usage": outcome.meta.get("usage"),
        "latency_ms": outcome.meta.get("latency_ms"),
        "wall_s": round(wall, 1),
        "counts": counts,
        "dropped_reasons": dict(outcome.dropped_reasons()) if hasattr(outcome, "dropped_reasons") else None,
    }
    (sheet_dir / f"run{run}.facts.json").write_text(json.dumps(facts, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"drawing_id": drawing_id, "run": run, **facts["run"],
            "accepted_members": len(facts["members"]), "accepted_rows": len(facts["table_rows"]),
            "hints": len(facts["hints"]), "rejected": len(facts["rejected"])}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outputs", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sheet", action="append", required=True, help="drawing_id:类别,类别 (柱/墙柱/墙身)")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--first-run", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    args = parser.parse_args(argv)
    if args.concurrency > 4:
        parser.error("at most 4 requests in flight")
    jobs = []
    for spec in args.sheet:
        drawing, _, cats = spec.partition(":")
        categories = [c for c in cats.split(",") if c] or ["柱", "墙柱", "墙身"]
        for run in range(args.first_run, args.first_run + args.runs):
            jobs.append((drawing, categories, run))
    args.out.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = [pool.submit(run_one, args.outputs, args.out, d, c, r, args.model) for d, c, r in jobs]
        for future in futures:
            try:
                row = future.result()
            except Exception as error:  # report and keep the other runs
                row = {"error": f"{type(error).__name__}: {error}"}
            print(json.dumps(row, ensure_ascii=False), flush=True)
            with _AUDIT_LOCK, (args.out / "runs.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
