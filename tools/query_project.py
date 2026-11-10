#!/usr/bin/env python3
"""Query the CDM-IR project through a bounded ContextPack."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.context import answer_question


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question")
    parser.add_argument("--context-dir", type=Path, required=True)
    parser.add_argument("--use-llm", action="store_true")
    arguments = parser.parse_args()
    answer = answer_question(
        arguments.question,
        context_dir=arguments.context_dir,
        use_llm=arguments.use_llm,
    )
    print(json.dumps(answer, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
