#!/usr/bin/env python3
"""Assemble a teacher-facing archive: code + curated layer products + analysis."""

from __future__ import annotations

import argparse
import os
import shutil
import zipfile
from pathlib import Path


COMPILER = Path(__file__).resolve().parents[1]
REPO = COMPILER.parent
OUTPUTS = COMPILER / "outputs"
DEFAULT_DRAWINGS = ("测试图", "测试图2", "测试图3", "测试图4")

CODE_ITEMS = (
    "cdm_ir",
    "tests",
    "tools",
    "docs",
    "schemas",
    "README.md",
    "requirements.txt",
)

LAYER_DIRS = (
    "knowledge",
    "spatial-observations",
    "building-model",
    "geometry",
)

DOCUMENT_FILES = (
    "summary.json",
    "manifest.json",
    "sheet_contexts.jsonl",
    "tables.jsonl",
    "query_catalog.json",
)

ROOT_FILES = ("manifest.json", "run-report.json", "workspace.json")


def _copytree(src: Path, dst: Path) -> None:
    if not src.exists():
        return
    shutil.copytree(
        src,
        dst,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns(
            "__pycache__",
            "*.pyc",
            ".hash-cache.json",
            ".DS_Store",
        ),
    )


def _copyfile(src: Path, dst: Path) -> None:
    if not src.is_file():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def stage_package(
    *,
    stage: Path,
    dwg_dir: Path,
    drawings: tuple[str, ...],
) -> Path:
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    code_root = stage / "代码" / "cdm-ir-compiler"
    for name in CODE_ITEMS:
        src = COMPILER / name
        dst = code_root / name
        if src.is_dir():
            _copytree(src, dst)
        else:
            _copyfile(src, dst)

    data = stage / "数据"
    for drawing in drawings:
        src_root = OUTPUTS / drawing
        dst_root = data / "分层产物" / drawing
        for name in ROOT_FILES:
            _copyfile(src_root / name, dst_root / name)
        for folder in LAYER_DIRS:
            _copytree(src_root / folder, dst_root / folder)
        for name in DOCUMENT_FILES:
            _copyfile(src_root / "documents" / name, dst_root / "documents" / name)
        for name in ("summary.json", "manifest.json"):
            _copyfile(
                src_root / "assertions" / name,
                dst_root / "assertions" / name,
            )
        _copyfile(
            src_root / "assertion-resolution" / "summary.json",
            dst_root / "assertion-resolution" / "summary.json",
        )

    for drawing in drawings:
        dwg = dwg_dir / f"{drawing}.dwg"
        _copyfile(dwg, data / "原始图纸" / dwg.name)

    _copytree(OUTPUTS / "查看器", data / "查看器")
    _copytree(OUTPUTS / "ifc试验", data / "ifc试验")
    _copytree(OUTPUTS / "控制台设计", data / "控制台设计")
    _copytree(OUTPUTS / "网格验证", data / "网格验证")
    _copytree(OUTPUTS / "桩竖向验证", data / "桩竖向验证")
    return stage


def write_readme(root: Path) -> None:
    (root / "给老师的说明.md").write_text(
        """# CDM-IR 导师演示包

这是结施图纸「层层解析」编译器的可展示切片：源码、四套真实 DWG 的分层产物、原始图纸，以及一份只读分析脚本。完整引擎缓存（LibreDWG/ObjectARX 原始导出，约 4 GB）未打入，以免无法转发。

## 打开顺序（约 10 分钟）

1. 先读本说明，再打开 `分析/四图漏斗.md`（已预生成）。
2. 用系统预览或 Blender / 在线 glTF 查看  
   `数据/分层产物/测试图/geometry/columns.glb`（54 个构件全成型，样板）。  
   再看测试图2 的同名 GLB（16→31：已编号梁接上轴长）。
3. 浏览器打开 `数据/查看器/index.html`（测试图建模回放，可离线）。
4. 如需看 IFC 试验：`数据/ifc试验/building.ifc`（测试图 54 个参数化构件原样导出，未并入主管线）。
5. 源码总图：`代码/cdm-ir-compiler/docs/01-项目分层规划.md`、`03-双通道读图总体架构.md`。

## 目录对应你关心的四层

| 你的分层 | 包内位置 |
| --- | --- |
| 第一层：整图解析事实 | 未整包附上（体积过大）。原始 DWG 在 `数据/原始图纸/` |
| 第二层：切页 / 图签 / 目录 | `数据/分层产物/*/documents/sheet_contexts.jsonl`、`tables.jsonl` |
| 第三层：页内提取 + 图文融合 | `knowledge/`（说明、桩表、砼等级、平法）+ `spatial-observations/`（候选）+ `building-model/`（对象槽） |
| 第四层：轻量建模 | `geometry/`（参数记录 + GLB）；`ifc试验/` 是交货试验 |

## 自己重跑分析

在解压后的本目录执行（只需系统 Python 3，不访问网络）：

```bash
python3 分析/summarize_four_drawings.py
```

会重写 `分析/四图漏斗.md` 与 `分析/四图漏斗.json`。

## 第三层现在卡在哪里（便于讨论）

- **接线**：数已在产物里，没接到对象上。测试图2 十五道梁轴长 25000 已在实例上，缺的是毫米换米。
- **对号**：平面无逐桩编号时，桩表 ZH1/ZH2 只能进类型目录，不能浇到 80/130 根桩上（桩顶不同）。
- **诚实边界**：无基础页不造桩；配筋冲突不进钢筋量；不默认全楼 C30。

工作记录见 `代码/cdm-ir-compiler/docs/工作台账.md`（W32 为最近一波收口）。
""",
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Assemble a teacher-facing archive.")
    parser.add_argument("--dwg-dir", type=Path, default=os.environ.get("CDM_IR_DWG_DIR"))
    parser.add_argument("--stage", type=Path, default=os.environ.get("CDM_IR_DEMO_STAGE"))
    parser.add_argument("--archive", type=Path, default=os.environ.get("CDM_IR_DEMO_ARCHIVE"))
    parser.add_argument(
        "--drawings",
        default=os.environ.get("CDM_IR_DEMO_DRAWINGS"),
        help="Colon-separated project names. Default: the four example drawing names.",
    )
    args = parser.parse_args(argv)
    if args.dwg_dir is None or args.stage is None or args.archive is None:
        raise SystemExit(
            "set CDM_IR_DWG_DIR, CDM_IR_DEMO_STAGE, and CDM_IR_DEMO_ARCHIVE "
            "(or pass --dwg-dir / --stage / --archive)"
        )
    dwg_dir = Path(args.dwg_dir)
    stage = Path(args.stage)
    archive = Path(args.archive)
    drawings = (
        tuple(item for item in str(args.drawings).split(":") if item)
        if args.drawings
        else DEFAULT_DRAWINGS
    )
    root = stage_package(stage=stage, dwg_dir=dwg_dir, drawings=drawings)
    write_readme(root)
    analysis_src = COMPILER / "tools" / "summarize_four_drawings.py"
    analysis_dst = root / "分析" / "summarize_four_drawings.py"
    analysis_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(analysis_src, analysis_dst)
    import subprocess
    import sys

    subprocess.run([sys.executable, str(analysis_dst)], check=True)

    if archive.exists():
        archive.unlink()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        for path in root.rglob("*"):
            if path.is_file():
                zipped.write(path, arcname=str(Path(root.name) / path.relative_to(root)))
    print(f"staged={root}")
    print(f"archive={archive}")
    print(f"archive_mb={archive.stat().st_size / (1 << 20):.1f}")


if __name__ == "__main__":
    main()
