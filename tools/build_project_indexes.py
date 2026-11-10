#!/usr/bin/env python3
"""Build compact CDM-IR property, spatial, relation, and summary indexes."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.indexes import build_project_indexes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "source-dir",
        "documents-dir",
        "evidence-dir",
        "spatial-observations-dir",
        "assertions-dir",
        "building-model-dir",
        "source-registry-dir",
        "artifacts-dir",
        "output-dir",
    ):
        parser.add_argument("--" + name, type=Path, required=True)
    arguments = parser.parse_args()
    manifest = build_project_indexes(
        source_dir=arguments.source_dir,
        documents_dir=arguments.documents_dir,
        evidence_dir=arguments.evidence_dir,
        spatial_observations_dir=arguments.spatial_observations_dir,
        assertions_dir=arguments.assertions_dir,
        building_model_dir=arguments.building_model_dir,
        source_registry_dir=arguments.source_registry_dir,
        artifacts_dir=arguments.artifacts_dir,
        output_dir=arguments.output_dir,
    )
    print(json.dumps(manifest["content_summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
