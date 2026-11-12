"""Information-retention probes for sheet-pack/2: questions answerable only with content the earlier,
whitelist-condensed pack (experiment A2) left out. One real call per sheet through the assist runner;
the reply is graded offline against truth computed from the raw rows.

    python tools/sheet_pack_probe.py --outputs <official outputs> --out <dir> --sheet 6D583 --sheet 25D9A --sheet 58634

The DeepSeek key is resolved inside the provider; nothing here reads, prints or stores it.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort
from cdm_ir.disciplines.structure.extractors.readers.sheet_members import ONLY_THIS_SHEET
from cdm_ir.disciplines.structure.extractors.readers.sheet_pack import SheetPack, build_sheet_pack
from cdm_ir.llm.assist import (
    AssistAuditLog,
    AssistBudget,
    AssistCandidates,
    AssistConfig,
    AssistItemResult,
    AssistRegistry,
    ItemState,
    ProjectAssistSettings,
    SchemaTask,
)
from cdm_ir.llm.assist.runner import AssistRunner, build_assist_prompt
from cdm_ir.vnext.credentials import redact

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sheet_members_probe import DEFAULT_MODEL, _RecordingAdapter  # noqa: E402

TASK_ID = "structure.sheet_pack_probe"

QUESTIONS: dict[str, list[tuple[str, str]]] = {
    "6D583": [
        ("P1", "平面定位图（plan 视图）里的闭合构件轮廓：线型定义为虚线的有几个？实线的有几个？虚线线型的划线长度与间隔长度各是多少"
               "（按数据里线型括号中的数值）？按本图的线型比例，这些虚线轮廓出图看起来是虚线还是连续线？虚线轮廓旁所标的是哪一类构件编号（写编号前缀）？"
               "numbers 写 dashed_count、solid_count、dash、gap；answer 写出图外观和编号前缀。"),
        ("P2", "墙柱配筋表中 YBZ-10 的截面大样：(1) 大样里一共画了几个钢筋点？(2) 其中几个位于墙柱本身范围内（不含伸出的墙身段）？"
               "(3) 这个数与表中 YBZ-10 纵筋一栏的根数是否一致？(4) 画了几道闭合箍筋？(5) 几根拉筋？"
               "numbers 写 dots_total、dots_in_column、table_bars、hoops、ties；answer 写一致或不一致及理由。"),
        ("P3", "图框与标题栏：(1) 设计单位的中文名称；(2) 标题栏里关于盖章的提示原文；(3) 左侧会签栏列出的专业（中文）。answer 依次写这三项。"),
    ],
    "25D9A": [
        ("P4", "视图「untitled#3」与「untitled#4」（图纸下部两个无标题的大样）中：各画了几个整圆？这些圆的直径数值是多少（按本数据的数值）？"
               "各有几段圆弧？numbers 写 circles_3、circles_4、diameter、arcs_3、arcs_4。"),
    ],
    "58634": [
        ("P5", "框架柱配筋表中 KZ-33（标高 18.850 - 主屋面(22.500) 那一格）的截面大样：(1) 画了几个纵筋点？"
               "(2) 按该格文字的角筋、b 边中部筋、h 边中部筋计算应有几根？(3) 两者是否一致？(4) 闭合箍几道？(5) 拉筋几根？"
               "numbers 写 dots、expected、hoops、ties；answer 写一致或不一致及理由。"),
    ],
}

_ALIAS = {"type": "string", "maxLength": 16}
PROBE_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["drawing_id", "answers"],
    "properties": {
        "drawing_id": {"type": "string", "maxLength": 40},
        "answers": {
            "type": "array",
            "maxItems": 10,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "answer", "numbers", "evidence"],
                "properties": {
                    "id": {"type": "string", "maxLength": 8},
                    "answer": {"type": "string", "maxLength": 600},
                    "numbers": {
                        "type": "array",
                        "maxItems": 12,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["name", "value"],
                            "properties": {"name": {"type": "string", "maxLength": 32}, "value": {"type": "number"}},
                        },
                    },
                    "evidence": {"type": "array", "maxItems": 80, "items": _ALIAS},
                    "note": {"type": "string", "maxLength": 300},
                },
            },
        },
    },
}
PROBE_EXAMPLE: Mapping[str, Any] = {
    "drawing_id": "<回显本图 drawing_id>",
    "answers": [{"id": "<题号>", "answer": "<文字答案>", "numbers": [{"name": "<名称>", "value": 0}], "evidence": ["<别名>"], "note": ""}],
}
RULES = (
    "只依据“三、本图数据”回答；数据里没有的写“数据中没有”，不要猜。",
    "evidence 写支撑答案的别名（大样、表格写单元格别名 G表-行-列；轮廓写 O 别名；文字写 T 别名）。",
    "回答的 drawing_id 必须回显本图 drawing_id。",
)


class SheetPackProbeTask(SchemaTask):
    task_id = TASK_ID
    prompt_version = "probe-1"
    rules_version = "probe-rules-1"
    answer_schema = PROBE_SCHEMA
    answer_example = PROBE_EXAMPLE
    rules = RULES
    thinking = "max"

    def __init__(self, questions: Sequence[tuple[str, str]]) -> None:
        self.questions = tuple(questions)
        self.instructions = "\n".join([
            "一、任务设定",
            "本工具检查图纸解析数据包是否保留了图上的信息。请只读下面“三、本图数据”这一张图的数据，回答以下问题：",
            *(f"- {qid}：{text}" for qid, text in self.questions),
            "“二、当前图纸信息”说明你正在处理哪一张图；只处理这一张图。",
        ])

    def allowed_refs(self, candidates: Any) -> frozenset[str]:
        pack: SheetPack = candidates.context["pack"]
        return frozenset(f"cad:{pack.drawing_id}:{h}" for item in pack.aliases.values() for h in item.handles)

    def verify(self, answer: Mapping[str, Any], candidates: Any) -> Sequence[AssistItemResult]:
        pack: SheetPack = candidates.context["pack"]
        out = []
        for index, item in enumerate(answer.get("answers") or (), start=1):
            cited = [str(a) for a in item.get("evidence") or () if str(a) in pack.aliases]
            refs = tuple(dict.fromkeys(f"cad:{pack.drawing_id}:{h}" for a in cited for h in pack.aliases[a].handles))
            payload = {"id": item.get("id"), "answer": item.get("answer"), "numbers": item.get("numbers"), "evidence": cited,
                       "note": item.get("note"), "hint_reason": "probe_answer"}
            out.append(AssistItemResult(f"probe:{index}", ItemState.ABSTAINED, payload, refs, (), "probe_answer"))
        return out


def candidates_for(pack: SheetPack) -> AssistCandidates:
    info = {
        "drawing_id": pack.drawing_id,
        "标题栏图号": pack.sheet_number,
        "图名": pack.title,
        "比例": pack.scale_text or "未写",
        "本图视图": [f"{v.title or '未命名'}（{v.kind}）" for v in pack.views],
        "说明": ONLY_THIS_SHEET,
        "回显要求": f"回答的 drawing_id 必须写 {pack.drawing_id}",
    }
    refs = {alias: f"cad:{pack.drawing_id}:{item.handles[0]}" for alias, item in pack.aliases.items() if item.handles}
    return AssistCandidates(view={"二、当前图纸信息": info, "三、本图数据": list(pack.lines)}, refs=refs, context={"pack": pack})


def run_one(outputs: Path, out: Path, drawing_id: str, model: str) -> dict:
    pack = build_sheet_pack(CompilerSheetEntityPort(outputs), drawing_id)
    task = SheetPackProbeTask(QUESTIONS[drawing_id])
    candidates = candidates_for(pack)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{drawing_id}.prompt.txt").write_text(build_assist_prompt(task, task.render_candidates(candidates)), encoding="utf-8")
    registry = AssistRegistry()
    registry.register(task)
    config = AssistConfig(assist_enabled=True, project=ProjectAssistSettings(enabled=True, tasks={TASK_ID: True}))
    provider = _RecordingAdapter.deepseek(model=model)
    provider.sink = out / f"{drawing_id}.answer.json"
    runner = AssistRunner(provider, config=config, registry=registry, cache=None,
                          audit=AssistAuditLog(out / f"audit-{drawing_id}.jsonl", redactor=redact))
    budget = AssistBudget.for_job(task.thinking, planned=1, max_calls=1, max_concurrency=1, split_allowance=0, split_on_truncation=False)
    started = time.time()
    outcome = runner.run(task, candidates, budget)
    row = {"drawing_id": drawing_id, "status": str(outcome.status), "reason": outcome.meta.get("reason"), "errors": outcome.meta.get("errors"),
           "usage": outcome.meta.get("usage"), "latency_ms": outcome.meta.get("latency_ms"), "wall_s": round(time.time() - started, 1),
           "pack_hash": pack.pack_hash, "answers": [dict(item.payload) for item in outcome.items]}
    (out / f"{drawing_id}.outcome.json").write_text(json.dumps(row, ensure_ascii=False, indent=1), encoding="utf-8")
    return row


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outputs", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sheet", action="append", required=True, choices=sorted(QUESTIONS))
    parser.add_argument("--model", default=DEFAULT_MODEL)
    args = parser.parse_args(argv)
    with ThreadPoolExecutor(max_workers=min(4, len(args.sheet))) as pool:
        for row in pool.map(lambda d: run_one(args.outputs, args.out, d, args.model), args.sheet):
            print(json.dumps({k: row[k] for k in ("drawing_id", "status", "reason", "errors", "wall_s")}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
