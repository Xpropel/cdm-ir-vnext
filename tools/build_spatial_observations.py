#!/opt/anaconda3/bin/python3
"""CLI for the stable spatial semantic layer build."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.observations import build_spatial_semantic_layer
from cdm_ir.observations.builder import (
    DEFAULT_CAD_IR_ROOT,
    DEFAULT_DOCUMENTS_DIR,
    DEFAULT_EVIDENCE_DIR,
    DEFAULT_FACTS_ROOT,
    DEFAULT_OUTPUT_DIR,
    DEFAULT_SOURCE_FACTS_DIR,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build the CDM-IR grid, view transforms, and candidate groups."
    )
    parser.add_argument("--facts-root", type=Path, default=DEFAULT_FACTS_ROOT)
    parser.add_argument("--cad-ir-root", type=Path, default=DEFAULT_CAD_IR_ROOT)
    parser.add_argument("--documents-dir", type=Path, default=DEFAULT_DOCUMENTS_DIR)
    parser.add_argument("--source-facts-dir", type=Path, default=DEFAULT_SOURCE_FACTS_DIR)
    parser.add_argument("--evidence-dir", type=Path, default=DEFAULT_EVIDENCE_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument(
        "--drawing-number",
        dest="drawing_numbers",
        action="append",
        help="Optional repeatable Sheet filter; omitted means every Sheet.",
    )
    parser.add_argument("--building-name", default="未命名建筑")
    parser.add_argument("--without-llm", action="store_true")
    args = parser.parse_args()

    manifest = build_spatial_semantic_layer(
        facts_root=args.facts_root,
        cad_ir_root=args.cad_ir_root,
        documents_dir=args.documents_dir,
        output_dir=args.output_dir,
        source_facts_dir=args.source_facts_dir,
        evidence_dir=args.evidence_dir,
        drawing_numbers=args.drawing_numbers,
        building_name=args.building_name,
        use_llm=not args.without_llm,
    )
    print(json.dumps(manifest["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
