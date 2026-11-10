#!/usr/bin/env python3
"""Build a CDM-IR document graph from typed or original LibreDWG facts."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.documents import build_document_graph


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fact-root", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--source-records", type=Path)
    parser.add_argument("--cad-ir-root", type=Path)
    args = parser.parse_args()
    manifest = build_document_graph(
        args.fact_root,
        args.output_dir,
        source_records_path=args.source_records,
        cad_ir_root=args.cad_ir_root,
    )
    print(json.dumps(manifest["content_summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
