#!/usr/bin/env python3
"""无 LLM 确定性回归（审查 Q2 固化）。

跑一次 ``build_project(use_llm=False, incremental=False)`` 到独立输出目录
（默认 ``outputs/回归验证/regression-no-llm``，**绝不写 outputs/测试图**），
然后与正式基线 ``outputs/测试图/manifest.json`` 的 ``project_summary`` 逐键比对，
剔除 LLM 派生键后输出 PASS/FAIL 与差异明细。

目标：1 分钟级、零 LLM 调用、跨机器可跑的确定性回归。

用法：
    /opt/anaconda3/bin/python3 tools/regression_no_llm.py
    /opt/anaconda3/bin/python3 tools/regression_no_llm.py --baseline-manifest ... --output-root ...
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.pipeline.project import DEFAULT_OUTPUT_ROOT, build_project

# LLM 派生键剔除清单（2026-08-15 实跑 use_llm=False 与基线逐键对比后确认）：
# - reading_knowledge.llm_call_total          基线 16 → 无 LLM 时 0（调用计数本身）
# - reading_knowledge.project_datums_resolved 基线 9 项 → 无 LLM 时 []（工程基准解读是 LLM 任务）
# - reading_knowledge.structured_table_kinds  表格结构化是 LLM 任务（本轮实跑恰好相等，
#   但换基线可能合理变化，按 LLM 参与原则剔除）
# - assertions / conflicts                    基线 1402/13 → 无 LLM 时 295/13
#   （LLM 语义观察产生的断言缺席；conflicts 本轮相等但计数含 LLM 断言，一并剔除）
# - property_selections                       基线 1367 → 无 LLM 时 260（随断言集缩小）
# - spatial_objects                           基线 23 → 无 LLM 时 22（标高解读
#   resolve_level_elevation 是 LLM 任务，解出标高后会多物化 1 个 Level）
# - reference_database.*                      对象定位器/关系/库大小随上述内容整体缩小
#   （93140/217775/70402048 → 88133/214827/68804608）
# 保留比对的确定性键：source_records、sheets、document_objects、candidate_groups、
# building_objects（实跑确认 42 不变）、cards（实跑确认 116 不变）、
# parametric_geometries、drawing_artifacts、raw_exports 等，必须逐键一致。
EXCLUDED_KEYS = (
    "reading_knowledge.llm_call_total",
    "reading_knowledge.project_datums_resolved",
    "reading_knowledge.structured_table_kinds",
    "assertions",
    "conflicts",
    "property_selections",
    "spatial_objects",
    "reference_database.object_locators",
    "reference_database.relations",
    "reference_database.size_bytes",
)


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            result.update(_flatten(item, path))
        return result
    return {prefix: value}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--baseline-manifest",
        type=Path,
        default=DEFAULT_OUTPUT_ROOT / "manifest.json",
        help="正式基线 manifest.json（默认 outputs/测试图/manifest.json）",
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=PROJECT_ROOT / "outputs" / "回归验证" / "regression-no-llm",
        help="回归构建输出目录（独立目录，不得指向正式产物）",
    )
    arguments = parser.parse_args()

    baseline_path = arguments.baseline_manifest.expanduser().resolve()
    output_root = arguments.output_root.expanduser().resolve()
    if output_root == baseline_path.parent:
        print("FAIL: 回归输出目录不得指向基线正式产物目录", file=sys.stderr)
        return 2

    baseline_summary = json.loads(baseline_path.read_text(encoding="utf-8"))[
        "project_summary"
    ]

    started = time.time()
    manifest = build_project(
        output_root=output_root,
        use_llm=False,
        incremental=False,
    )
    elapsed = time.time() - started
    fresh_summary = manifest["project_summary"]

    baseline_flat = _flatten(baseline_summary)
    fresh_flat = _flatten(fresh_summary)
    all_keys = sorted(set(baseline_flat) | set(fresh_flat))

    failures: list[str] = []
    skipped: list[str] = []
    for key in all_keys:
        excluded = any(
            key == item or key.startswith(item + ".") for item in EXCLUDED_KEYS
        )
        baseline_value = baseline_flat.get(key, "<missing>")
        fresh_value = fresh_flat.get(key, "<missing>")
        if baseline_value == fresh_value:
            continue
        line = f"  {key}: baseline={baseline_value!r} no_llm={fresh_value!r}"
        if excluded:
            skipped.append(line)
        else:
            failures.append(line)

    print(f"构建耗时: {elapsed:.1f}s (use_llm=False, incremental=False)")
    print(f"比对键数: {len(all_keys)}（剔除 LLM 派生键 {len(EXCLUDED_KEYS)} 组）")
    if skipped:
        print("LLM 派生键差异（预期内，已剔除）:")
        for line in skipped:
            print(line)
    if failures:
        print("确定性键差异（回归失败）:")
        for line in failures:
            print(line)
        print("FAIL")
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
