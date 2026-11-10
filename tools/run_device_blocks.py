"""开发期跑设备块引擎：python tools/run_device_blocks.py --project Y-7-electrical

指挥官接线前的手动入口。产物写到
outputs/<project>/components/device_blocks/。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.pipeline.context import context_from_output_root, resolve_output_root
from cdm_ir.spatial.device_block_extractor import run_project_device_block_extraction


def main() -> None:
    parser = argparse.ArgumentParser(description="设备块普查 + 身份引擎")
    parser.add_argument("--project", required=True, help="outputs/ 下的项目名")
    parser.add_argument(
        "--disciplines",
        nargs="*",
        default=None,
        help="覆盖专业清单（缺省读 workspace）",
    )
    args = parser.parse_args()

    root = resolve_output_root(project=args.project)
    ctx = context_from_output_root(root, use_llm=False, incremental=False)
    manifest = run_project_device_block_extraction(
        documents_dir=root / "documents",
        cad_ir_root=ctx.cad_ir_input,
        output_dir=root / "components" / "device_blocks",
        disciplines=args.disciplines,
    )
    print(json.dumps(manifest["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
