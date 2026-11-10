"""Write an empty ObjectARX export so L0 can register a Libre-only Y-7 volume."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


DETAIL_FILES = (
    "database_objects.jsonl",
    "entities.jsonl",
    "block_records.jsonl",
    "symbol_records.jsonl",
    "layouts.jsonl",
    "dictionary_entries.jsonl",
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--libre-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    libre = args.libre_root.expanduser().resolve()
    destination = args.output.expanduser().resolve()
    manifest = json.loads((libre / "manifest.json").read_text(encoding="utf-8"))
    source = dict(manifest.get("source") or {})
    destination.mkdir(parents=True, exist_ok=True)
    payload = {
        "engine": "objectarx",
        "status": "unavailable",
        "source": source,
    }
    (destination / "manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    for name in DETAIL_FILES:
        (destination / name).write_text("", encoding="utf-8")
    print(destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
