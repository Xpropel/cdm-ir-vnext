#!/usr/bin/env python3
"""Build common CDM-IR source facts from formal ObjectARX exports."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.source import build_objectarx_facts


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compile formal ObjectARX facts into the common CDM-IR L1 package."
    )
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--source-dwg", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    arguments = parser.parse_args()
    manifest = build_objectarx_facts(
        source_root=arguments.source_root,
        source_dwg=arguments.source_dwg,
        output_dir=arguments.output_dir,
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
