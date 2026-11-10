#!/usr/bin/env python3
"""Reference the DWG and both untouched raw parser exports as L0 artifacts."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.artifacts import build_artifact_catalog


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dwg", type=Path, required=True)
    parser.add_argument("--libredwg-result-root", type=Path, required=True)
    parser.add_argument("--objectarx-result-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    arguments = parser.parse_args()
    manifest = build_artifact_catalog(
        dwg_path=arguments.dwg,
        libredwg_result_root=arguments.libredwg_result_root,
        objectarx_result_root=arguments.objectarx_result_root,
        output_dir=arguments.output_dir,
    )
    print(json.dumps(manifest["content_summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
