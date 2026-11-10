#!/usr/bin/env python3
"""Build canonical column types, runs, and design segments."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.model import build_building_model


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spatial-observations-dir", type=Path, required=True)
    parser.add_argument("--assertions-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    arguments = parser.parse_args()
    manifest = build_building_model(
        spatial_observations_dir=arguments.spatial_observations_dir,
        assertions_dir=arguments.assertions_dir,
        output_dir=arguments.output_dir,
    )
    print(json.dumps(manifest["content_summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
