#!/usr/bin/env python3
"""Build CDM-IR typed source facts from one LibreDWG result package."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.source import build_source_facts


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compile a LibreDWG result package into CDM-IR source facts."
    )
    parser.add_argument(
        "--source-root",
        type=Path,
        required=True,
        help="LibreDWG result directory containing manifest.json and objects.jsonl",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="Destination directory for source_records.jsonl and source_relations.jsonl",
    )
    parser.add_argument(
        "--dwg",
        type=Path,
        help="Current DWG file whose content hash becomes artifact_revision_id",
    )
    arguments = parser.parse_args()
    manifest = build_source_facts(
        arguments.source_root,
        arguments.output_dir,
        source_dwg=arguments.dwg,
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
