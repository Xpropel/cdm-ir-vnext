#!/usr/bin/env python3
"""Export desktop/dsh/fixtures/capabilities.dump.json from the Python catalog.

The dump is the cad-tools HTTP fallback. Do not hand-edit the JSON.

Usage (repo root, Python >= 3.10):
  python3 desktop/dsh/scripts/export-capabilities-dump.py
  python3 desktop/dsh/scripts/export-capabilities-dump.py --check
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# slots / PEP 604 live in the catalog import graph; fail before that import.
if sys.version_info < (3, 10):
    print(
        "Python >= 3.10 required "
        f"(got {sys.version_info.major}.{sys.version_info.minor} at {sys.executable}).\n"
        "Use the project interpreter:\n"
        "  /opt/anaconda3/bin/python desktop/dsh/scripts/export-capabilities-dump.py --check",
        file=sys.stderr,
    )
    raise SystemExit(1)

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cdm_ir.vnext.desktop_bridge.capabilities_dump import (  # noqa: E402
    DEFAULT_DUMP_PATH,
    catalog_dump_rows,
    render_capabilities_dump,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if the fixture is stale (does not write)",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=DEFAULT_DUMP_PATH,
        help="fixture path (default: desktop/dsh/fixtures/capabilities.dump.json)",
    )
    args = parser.parse_args(argv)
    text = render_capabilities_dump()
    rows = catalog_dump_rows()
    if args.check:
        current = args.output.read_text(encoding="utf-8") if args.output.is_file() else ""
        if current != text:
            print(f"stale: {args.output}", file=sys.stderr)
            print(
                "Regenerate the fixture from the Python catalog:\n"
                "  python3 desktop/dsh/scripts/export-capabilities-dump.py",
                file=sys.stderr,
            )
            return 1
        print(f"ok {len(rows)} rows {args.output}")
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text, encoding="utf-8")
    print(f"wrote {len(rows)} rows -> {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
