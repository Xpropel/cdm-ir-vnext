#!/usr/bin/env python3
"""Build all-Sheet evidence references for one CDM-IR sample."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.evidence import build_sheet_evidence


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Index source records and CAD occurrences under every Sheet/View bbox."
    )
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--documents-dir", type=Path, required=True)
    parser.add_argument("--cad-ir-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    arguments = parser.parse_args()
    manifest = build_sheet_evidence(
        source_dir=arguments.source_dir,
        documents_dir=arguments.documents_dir,
        cad_ir_root=arguments.cad_ir_root,
        output_dir=arguments.output_dir,
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
