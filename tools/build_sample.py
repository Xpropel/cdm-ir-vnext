#!/usr/bin/env python3
"""Build the first integrated CDM-IR package for a LibreDWG drawing."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.pipeline import build_sample
from cdm_ir.pipeline.sample import (
    DEFAULT_CAD_IR_ROOT,
    DEFAULT_LIBREDWG_ROOT,
    DEFAULT_OUTPUT_ROOT,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--libredwg-root", type=Path, default=DEFAULT_LIBREDWG_ROOT)
    parser.add_argument("--cad-ir-root", type=Path, default=DEFAULT_CAD_IR_ROOT)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--without-llm", action="store_true")
    arguments = parser.parse_args()

    manifest = build_sample(
        libredwg_root=arguments.libredwg_root,
        cad_ir_root=arguments.cad_ir_root,
        output_root=arguments.output_root,
        use_llm=not arguments.without_llm,
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
