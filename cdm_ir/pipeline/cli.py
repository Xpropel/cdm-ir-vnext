"""Unified CLI: list components, or run one / several / all pipeline units."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from cdm_ir.disciplines import (
    ACTIVE_DISCIPLINES,
    ALL_DISCIPLINES,
    FROZEN_DISCIPLINES,
    is_frozen_discipline,
    normalize_disciplines,
    specs,
)

from cdm_ir.projects import load_project_profile

from .context import RunContext, context_from_output_root, resolve_output_root
from .defaults import require_env_path
from .project import (
    DEFAULT_DWG_PATH,
    DEFAULT_LIBREDWG_CAD_IR_ROOT,
    DEFAULT_LIBREDWG_ROOT,
    DEFAULT_OBJECTARX_ROOT,
    DEFAULT_OUTPUT_ROOT,
)
from .runner import MissingUnitInputs, run_pipeline
from .units import UNITS, inventory_payload


KIND_TITLES = {
    "llm": "LLM 应用器",
    "extractor": "提取器（确定性）",
    "tch": "天正解码器",
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m cdm_ir",
        description="CDM-IR：列出组件，执行管线，或叠提取结果到原图底图。",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    list_parser = sub.add_parser("list", help="列出可执行单元与组件清单")
    list_parser.add_argument("--json", action="store_true")
    list_parser.add_argument(
        "--runnable",
        action="store_true",
        help="只打印可单独/组合执行的单元",
    )
    list_parser.add_argument(
        "--disciplines",
        action="store_true",
        help="列出五专业入口；给定 --project/--output-root 时对照档案 sample_drawings",
    )
    list_parser.add_argument("--project", help="outputs/ 下的项目名，例如 <project>")
    list_parser.add_argument("--output-root", type=Path)
    run_parser = sub.add_parser("run", help="执行一个、一组或全部单元")
    _add_run_arguments(run_parser)
    preview_parser = sub.add_parser(
        "preview",
        help="2D_shower：原图底图上叠已有提取结果，不重跑提取、不进默认管线",
    )
    _add_preview_arguments(preview_parser)
    args = parser.parse_args(argv)
    if args.command == "list":
        return _command_list(args)
    if args.command == "preview":
        from cdm_ir.preview.cli import command_preview

        return command_preview(args)
    return _command_run(args)


def _add_preview_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", help="outputs/ 下的项目名，例如 <project>")
    parser.add_argument("--output-root", type=Path)
    parser.add_argument(
        "--drawing",
        action="append",
        dest="drawings",
        metavar="SHEET",
        help="图号，可重复。缺省：--underlay-only 出全部切页；叠层则出该提取器已有观察的每一页",
    )
    parser.add_argument(
        "--only",
        action="append",
        dest="only",
        metavar="UNIT",
        help="叠哪一个提取器（可重复）。支持 dimension_extractor / region_extractor / annotation_extractor / axis_extractor / table_extractor / candidates。与 --underlay-only / --geometry 三选一",
    )
    parser.add_argument(
        "--underlay-only",
        action="store_true",
        help="2D_shower 整页模式：只出原图底图（outputs/<project>/previews/{id}.png），不读提取观察、不叠层",
    )
    parser.add_argument(
        "--geometry",
        type=Path,
        metavar="PATH",
        help="2D_shower：只画矩形转换器工作集 JSON（entities[].world / sheet_mm），不画整页其余实体",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="子集 PNG 路径或目录。缺省写在 geometry JSON 旁。禁止覆盖 previews/{图号}.png",
    )
    parser.add_argument("--dpi", type=int, default=300)


def _add_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", help="outputs/ 下的项目名，例如 <project>")
    parser.add_argument("--output-root", type=Path)
    parser.add_argument("--dwg", type=Path)
    parser.add_argument("--libredwg-root", type=Path)
    parser.add_argument("--libredwg-cad-ir-root", type=Path)
    parser.add_argument("--objectarx-root", type=Path)
    parser.add_argument("--building-name")
    parser.add_argument("--without-llm", action="store_true")
    parser.add_argument("--no-incremental", action="store_true")
    parser.add_argument(
        "--only",
        action="append",
        dest="only",
        metavar="UNIT",
        help="只跑这些单元（可重复）。缺输入时失败，除非同时给 --with-deps",
    )
    parser.add_argument(
        "--modules",
        dest="modules",
        help="逗号分隔的单元或组（extractors / reading_parts / spatial_downstream / scene_inputs）",
    )
    parser.add_argument(
        "--from",
        dest="from_unit",
        help="从该单元起跑它以及被它失效的下游（不重跑阅读层，除非它就是阅读层）",
    )
    parser.add_argument(
        "--all",
        dest="run_all",
        action="store_true",
        help="全量 L0–L8，走冻结的 build_project，保留既有指纹",
    )
    parser.add_argument(
        "--with-deps",
        action="store_true",
        help="与 --only 连用：缺的依赖一并跑",
    )
    parser.add_argument(
        "--discipline",
        action="append",
        dest="disciplines",
        metavar="NAME",
        help="专业入口：architecture/structure，可重复，或 all（机电三专业已冻结）",
    )


def _command_list(args: argparse.Namespace) -> int:
    payload = inventory_payload()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.runnable:
        _print_runnable()
        return 0
    if args.disciplines:
        profile = None
        if args.project or args.output_root:
            root = resolve_output_root(
                project=args.project,
                output_root=args.output_root,
            )
            profile = load_project_profile(root)
        _print_disciplines(profile)
        return 0
    _print_inventory(payload)
    return 0


def _print_disciplines(profile=None) -> None:
    print("五专业入口（共享 L0–L2；L3 起按专业分流）")
    print("当前只跑建筑 / 结构。电气 / 暖通 / 给排水已冻结，规则包保留。")
    print("默认只跑 structure，兼容现有结施项目。")
    print()
    samples = dict(profile.sample_drawings) if profile and profile.sample_drawings else {}
    for spec in specs():
        state = "冻结" if is_frozen_discipline(spec.id) else "在跑"
        sample = samples.get(spec.id)
        if sample:
            path = Path(sample)
            if not path.is_file() and profile is not None:
                path = profile.output_root / sample
            exists = "有图" if path.is_file() else "缺图"
            print(f"  {spec.id:12} {spec.title}  {spec.drawing_prefix}  [{exists}] [{state}]")
            print(f"    模块 {spec.package}")
            print(f"    样本  {Path(sample).name}")
        else:
            print(f"  {spec.id:12} {spec.title}  {spec.drawing_prefix}  [{state}]")
            print(f"    模块 {spec.package}")
    print()
    print("用法：")
    print("  python -m cdm_ir list --disciplines")
    print("  python -m cdm_ir list --disciplines --project <project>")
    print("  python -m cdm_ir run --project <project> --discipline structure --only L3_L4_spatial_observations")
    print("  python -m cdm_ir run --project <project> --discipline architecture --dwg <建筑DWG>")
    print("  python -m cdm_ir run --project <project> --discipline all --only L3_L4_spatial_observations")
    print("在跑：" + ", ".join(ACTIVE_DISCIPLINES))
    print("冻结：" + ", ".join(FROZEN_DISCIPLINES))
    print("专业 id：" + ", ".join(ALL_DISCIPLINES))


def _print_inventory(payload: dict) -> None:
    print(
        "CDM-IR 组件清单：%d 个功能组件，%d 个可执行单元"
        "（其中全量链 %d，可单跑附加 %d）。"
        % (
            payload["component_count"],
            payload["runnable_unit_count"],
            payload["default_pipeline_count"],
            payload["standalone_count"],
        )
    )
    print()
    for kind, title in KIND_TITLES.items():
        items = payload["components"].get(kind) or []
        print(f"## {title}（{len(items)}）")
        for item in items:
            runnable = item["runnable"] or "（嵌在上游，不单独排程）"
            print(f"  - {item['title']}")
            print(f"      路径 {item['path']}")
            print(f"      执行 {runnable}")
            print(f"      {item['description']}")
        print()
    print(f"## 全量管线阶段（{sum(1 for unit in UNITS if unit.in_default_pipeline)}，可用 --all）")
    for unit in UNITS:
        if unit.in_default_pipeline:
            print(f"  - {unit.id}  {unit.title}")
    print()
    print("## 可单跑附加单元")
    for unit in UNITS:
        if not unit.in_default_pipeline:
            print(f"  - {unit.id}  {unit.title}")
    print()
    print("用法：")
    print("  python -m cdm_ir run --project <project> --only axis_extractor")
    print("  python -m cdm_ir run --project <project> --only annotation_extractor")
    print("  python -m cdm_ir run --project <project> --only dimension_extractor")
    print("  python -m cdm_ir run --project <project> --only table_extractor")
    print("  python -m cdm_ir run --project <project> --only region_extractor")
    print("  python -m cdm_ir run --project <project> --only line_bucket_extractor")
    print("  python -m cdm_ir run --project <project> --only block_census_extractor")
    print("  python -m cdm_ir run --project <project> --only 2D_shower")
    print("  python -m cdm_ir run --project <project> --only audit_plot_coverage")
    print("  python -m cdm_ir run --project <project> --only assembly_index")
    print("  python -m cdm_ir run --project <project> --only L3_L4_spatial_observations")
    print("  python -m cdm_ir run --project <project> --modules extractors")
    print("  python -m cdm_ir run --project <project> --from spatial")
    print("  python -m cdm_ir run --project <project> --all")


def _print_runnable() -> None:
    print("可执行单元")
    for unit in UNITS:
        mark = "全量" if unit.in_default_pipeline else "单跑"
        print(f"  [{mark}] {unit.id:28} {unit.title}")
    print()
    print("组：extractors / reading_parts / spatial_downstream / scene_inputs / all")


def _command_run(args: argparse.Namespace) -> int:
    modules = (
        [item.strip() for item in args.modules.split(",") if item.strip()]
        if args.modules
        else None
    )
    if not (args.only or modules or args.from_unit or args.run_all):
        print(
            "error: 请指定 --only UNIT / --modules A,B / --from UNIT / --all",
            file=sys.stderr,
        )
        return 2
    run_all = bool(args.run_all)
    try:
        ctx = _build_context(args, require_existing=not run_all)
    except (FileNotFoundError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if args.without_llm and (
        run_all
        or (args.only and any("reading" in item or item in {"llm"} for item in (args.only or [])))
        or (modules and any("reading" in item or item == "llm" for item in modules))
    ):
        print(
            "warning: --without-llm 会把说明/平法写成 not_requested；"
            "若要保留已有 knowledge/，不要带这个开关去重跑阅读层。",
            file=sys.stderr,
        )
    try:
        report = run_pipeline(
            ctx,
            only=args.only,
            modules=modules,
            from_unit=args.from_unit,
            run_all=run_all,
            with_deps=args.with_deps,
        )
    except MissingUnitInputs as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except FileNotFoundError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except KeyError as error:
        print(f"error: {error}", file=sys.stderr)
        print("可用单元见：python -m cdm_ir list --runnable", file=sys.stderr)
        return 2
    print(json.dumps(report.to_json(), ensure_ascii=False, indent=2))
    if report.project_manifest and report.mode == "all":
        print(
            json.dumps(
                report.project_manifest.get("project_summary") or {},
                ensure_ascii=False,
                indent=2,
            )
        )
    return _exit_code_for(report)


def _exit_code_for(report) -> int:
    """Nonzero only on real unit failures (e.g. underlay sheets that errored)."""

    for result in report.results.values():
        if not isinstance(result, dict):
            continue
        if int(result.get("failed_sheets") or 0) or int(
            result.get("failed_projects") or 0
        ):
            return 1
    return 0


def _build_context(args: argparse.Namespace, *, require_existing: bool) -> RunContext:
    output_root = None
    if args.output_root or args.project:
        output_root = resolve_output_root(
            project=args.project,
            output_root=args.output_root,
            default=None,
        )
    elif require_existing:
        raise ValueError("选择性执行需要 --project 或 --output-root，以便复用已有产物")
    else:
        destination = args.output_root or DEFAULT_OUTPUT_ROOT
        if destination is None:
            raise ValueError("全量执行需要 --project、--output-root 或环境变量 CDM_IR_OUTPUT_ROOT")
        output_root = Path(destination)

    use_llm = not args.without_llm
    incremental = not args.no_incremental
    disciplines = normalize_disciplines(args.disciplines)
    frozen = [item for item in disciplines if is_frozen_discipline(item)]
    if args.disciplines and frozen:
        print(
            "已冻结，跳过身份：" + "、".join(frozen) + "。当前只跑建筑 / 结构。",
            file=sys.stderr,
        )
    if require_existing and output_root.is_dir():
        try:
            return context_from_output_root(
                output_root,
                dwg_path=args.dwg,
                libredwg_root=args.libredwg_root,
                libredwg_cad_ir_root=args.libredwg_cad_ir_root,
                objectarx_root=args.objectarx_root,
                building_name=args.building_name,
                use_llm=use_llm,
                incremental=incremental,
                disciplines=disciplines if args.disciplines else None,
            )
        except FileNotFoundError:
            if args.dwg and args.libredwg_root and args.libredwg_cad_ir_root:
                pass
            else:
                raise
    return RunContext(
        drawing=args.dwg or DEFAULT_DWG_PATH or require_env_path("CDM_IR_DWG_PATH"),
        libre_input=args.libredwg_root or DEFAULT_LIBREDWG_ROOT or require_env_path("CDM_IR_LIBREDWG_ROOT"),
        cad_ir_input=(
            args.libredwg_cad_ir_root
            or DEFAULT_LIBREDWG_CAD_IR_ROOT
            or require_env_path("CDM_IR_CAD_IR_ROOT")
        ),
        objectarx_input=(
            args.objectarx_root
            or DEFAULT_OBJECTARX_ROOT
            or require_env_path("CDM_IR_OBJECTARX_ROOT")
        ),
        destination=output_root,
        building_name=args.building_name or "未命名建筑",
        use_llm=use_llm,
        incremental=incremental,
        disciplines=disciplines,
    )
