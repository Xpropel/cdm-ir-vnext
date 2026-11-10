#!/usr/bin/env python3
"""Build LLM-facing cards and compact evidence summaries."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.context import build_context_layer


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--documents-dir", type=Path, required=True)
    parser.add_argument("--spatial-observations-dir", type=Path, required=True)
    parser.add_argument("--assertions-dir", type=Path, required=True)
    parser.add_argument("--building-model-dir", type=Path, required=True)
    parser.add_argument("--geometry-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    arguments = parser.parse_args()
    manifest = build_context_layer(
        source_dir=arguments.source_dir,
        documents_dir=arguments.documents_dir,
        spatial_observations_dir=arguments.spatial_observations_dir,
        assertions_dir=arguments.assertions_dir,
        building_model_dir=arguments.building_model_dir,
        geometry_dir=arguments.geometry_dir,
        output_dir=arguments.output_dir,
    )
    print(json.dumps(manifest["content_summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
