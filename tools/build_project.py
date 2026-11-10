#!/usr/bin/env python3
"""Build the complete L0-L8 CDM-IR project package for one DWG."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.pipeline.cli import main as cdm_ir_main  # noqa: E402
from cdm_ir.pipeline.project import (  # noqa: E402
    DEFAULT_DWG_PATH,
    DEFAULT_LIBREDWG_CAD_IR_ROOT,
    DEFAULT_LIBREDWG_ROOT,
    DEFAULT_OBJECTARX_ROOT,
    DEFAULT_OUTPUT_ROOT,
    build_project,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dwg", type=Path, default=DEFAULT_DWG_PATH)
    parser.add_argument("--libredwg-root", type=Path, default=DEFAULT_LIBREDWG_ROOT)
    parser.add_argument(
        "--libredwg-cad-ir-root",
        type=Path,
        default=DEFAULT_LIBREDWG_CAD_IR_ROOT,
    )
    parser.add_argument("--objectarx-root", type=Path, default=DEFAULT_OBJECTARX_ROOT)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--project", help="outputs/ 下的项目名；与 --output-root 二选一")
    parser.add_argument("--building-name")
    parser.add_argument("--discipline", action="append", dest="disciplines")
    parser.add_argument("--without-llm", action="store_true")
    parser.add_argument(
        "--no-incremental",
        action="store_true",
        help="Force a full rebuild instead of fingerprint reuse.",
    )
    parser.add_argument("--only", action="append", dest="only")
    parser.add_argument("--modules")
    parser.add_argument("--from", dest="from_unit")
    parser.add_argument("--with-deps", action="store_true")
    arguments = parser.parse_args()

    if (
        arguments.only
        or arguments.modules
        or arguments.from_unit
        or arguments.project
        or arguments.disciplines
    ):
        argv = ["run"]
        if arguments.project:
            argv.extend(["--project", arguments.project])
        if arguments.output_root != DEFAULT_OUTPUT_ROOT or arguments.project:
            argv.extend(["--output-root", str(arguments.output_root)])
        if arguments.dwg != DEFAULT_DWG_PATH:
            argv.extend(["--dwg", str(arguments.dwg)])
        if arguments.libredwg_root != DEFAULT_LIBREDWG_ROOT:
            argv.extend(["--libredwg-root", str(arguments.libredwg_root)])
        if arguments.libredwg_cad_ir_root != DEFAULT_LIBREDWG_CAD_IR_ROOT:
            argv.extend(["--libredwg-cad-ir-root", str(arguments.libredwg_cad_ir_root)])
        if arguments.objectarx_root != DEFAULT_OBJECTARX_ROOT:
            argv.extend(["--objectarx-root", str(arguments.objectarx_root)])
        if arguments.building_name:
            argv.extend(["--building-name", arguments.building_name])
        if arguments.without_llm:
            argv.append("--without-llm")
        if arguments.no_incremental:
            argv.append("--no-incremental")
        if arguments.with_deps:
            argv.append("--with-deps")
        for discipline in arguments.disciplines or ():
            argv.extend(["--discipline", discipline])
        for unit in arguments.only or ():
            argv.extend(["--only", unit])
        if arguments.modules:
            argv.extend(["--modules", arguments.modules])
        if arguments.from_unit:
            argv.extend(["--from", arguments.from_unit])
        if not (arguments.only or arguments.modules or arguments.from_unit):
            argv.append("--all")
        return cdm_ir_main(argv)

    manifest = build_project(
        dwg_path=arguments.dwg,
        libredwg_root=arguments.libredwg_root,
        libredwg_cad_ir_root=arguments.libredwg_cad_ir_root,
        objectarx_root=arguments.objectarx_root,
        output_root=arguments.output_root,
        building_name=arguments.building_name,
        use_llm=not arguments.without_llm,
        incremental=not arguments.no_incremental,
    )
    print(json.dumps(manifest["project_summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
