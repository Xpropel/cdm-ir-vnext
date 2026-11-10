#!/usr/bin/env python3
"""Read one canonical CDM-IR object through the project reference database."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.storage import read_indexed_object


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("object_id")
    parser.add_argument("--database", type=Path, required=True)
    arguments = parser.parse_args()
    record = read_indexed_object(arguments.database, arguments.object_id)
    if record is None:
        print(json.dumps({"status": "not_found", "object_id": arguments.object_id}, ensure_ascii=False))
        return 1
    print(json.dumps(record, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
