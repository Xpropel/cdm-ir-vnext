"""开发期直跑管线网络提取（不注册单元，接线由指挥官统一做）。

- 机电项目：产物写 outputs/<proj>/components/pipe_network/；
- 阴性对照：结施梁板平面页强行套给排水规则跑一遍——
  梁双线没有 DN/系统代号注写，预期全部 unresolved，引擎不许崩。
  对照产物写 outputs/<negative>/components/pipe_network_negative_control/。

项目路径只从 ``--project`` / ``--cad-ir`` 或环境变量读取，没有内置图纸路径。
例（Y-7）::

    python tools/run_pipe_network_dev.py mep \\
      --project Y-7-plumbing --cad-ir "$CDM_IR_CAD_IR_ROOT" \\
      --project Y-7-hvac --cad-ir "$CDM_IR_HVAC_CAD_IR"
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

COMPILER_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(COMPILER_ROOT))

from cdm_ir.core.facts import load_cad_facts
from cdm_ir.core.io import write_json, write_jsonl
from cdm_ir.core.revision import revision_key
from cdm_ir.primitives.coords import parse_sheet_scale
from cdm_ir.spatial.network_extractor import (
    collect_network_view_lines,
    encode_splines_as_polylines,
    extract_sheet_network,
    frame_strip_box,
    run_project_pipe_network_extraction,
)

NEGATIVE_VIEW_TYPES = {"beam_plan", "slab_plan"}


def run_mep_projects(projects: dict[str, str]) -> None:
    if not projects:
        raise SystemExit(
            "run_pipe_network_dev: need --project/--cad-ir pairs "
            "(example: --project Y-7-plumbing --cad-ir \"$CDM_IR_CAD_IR_ROOT\")"
        )
    for project, cad_ir in projects.items():
        output_root = COMPILER_ROOT / "outputs" / project
        manifest = run_project_pipe_network_extraction(
            documents_dir=output_root / "documents",
            cad_ir_root=cad_ir,
            output_dir=output_root / "components" / "pipe_network",
            facts_root=output_root / "source",
        )
        print(f"== {project}")
        print(json.dumps(manifest["summary"], ensure_ascii=False, indent=2))


def run_negative_control(negative_project: str, negative_cad_ir: str) -> None:
    """结施梁板页套 plumbing 规则：预期零身份、全 unresolved、不崩。"""

    from cdm_ir.disciplines.plumbing.rules import pipe_run
    from cdm_ir.documents.contexts import load_sheet_contexts
    from cdm_ir.spatial.annotation_extractor import extract_sheet_annotations

    output_root = COMPILER_ROOT / "outputs" / negative_project
    documents_dir = output_root / "documents"
    destination = output_root / "components" / "pipe_network_negative_control"
    destination.mkdir(parents=True, exist_ok=True)

    key = revision_key(output_root / "source", documents_dir, Path(negative_cad_ir))
    facts = load_cad_facts(negative_cad_ir)
    spline_objects, spline_geometries = encode_splines_as_polylines(
        facts.objects, facts.geometries
    )
    observations = []
    for context in load_sheet_contexts(documents_dir):
        if str(context.get("view_type") or "") not in NEGATIVE_VIEW_TYPES:
            continue
        scale = parse_sheet_scale(context)
        lines = collect_network_view_lines(
            context,
            revision_key=key,
            objects=facts.objects,
            occurrences_by_object=facts.occurrences_by_object,
            geometries=facts.geometries,
            transforms=facts.transforms,
            spline_objects=spline_objects,
            spline_geometries=spline_geometries,
        )
        annotation_observation = extract_sheet_annotations(
            context,
            revision_key=key,
            objects=facts.objects,
            occurrences_by_object=facts.occurrences_by_object,
            geometries=facts.geometries,
            transforms=facts.transforms,
            discipline="plumbing",
        )
        strip = frame_strip_box(
            context,
            scale=scale,
            strip_paper_mm=pipe_run.NETWORK_PARAMS.title_strip_paper_mm,
        )
        observations.append(
            extract_sheet_network(
                context,
                revision_key=key,
                lines=lines,
                objects_by_ref=facts.objects_by_ref,
                furniture_boxes=[(strip, "frame_edge_strip")] if strip else (),
                annotations=annotation_observation.get("annotations") or (),
                discipline="plumbing",
                params=pipe_run.NETWORK_PARAMS,
                binder=pipe_run.bind_network_identities,
            )
        )

    total_chains = sum(item["counts"]["chain_count"] for item in observations)
    identified = sum(item["counts"]["identified_chain_count"] for item in observations)
    manifest = {
        "schema_version": "0.1.0",
        "package_kind": "cdm-ir-pipe-network-negative-control",
        "revision_key": key,
        "note": "结施梁板页套 plumbing 规则的阴性对照：identified 应为 0",
        "summary": {
            "sheet_count": len(observations),
            "chain_count": total_chains,
            "identified_chain_count": identified,
            "unresolved_chain_count": total_chains - identified,
            "unresolved_ratio": round((total_chains - identified) / total_chains, 4)
            if total_chains
            else None,
            "corridor_count": sum(
                item["counts"]["corridor_count"] for item in observations
            ),
            "identified_corridor_count": sum(
                item["counts"]["identified_corridor_count"] for item in observations
            ),
        },
        "sheets": [
            {"drawing_number": item["drawing_number"], **item["counts"]}
            for item in observations
        ],
    }
    write_jsonl(destination / "observations.jsonl", observations)
    write_json(destination / "manifest.json", manifest)
    print(f"== 阴性对照（{negative_project} 梁板页 × plumbing 规则）")
    print(json.dumps(manifest["summary"], ensure_ascii=False, indent=2))


def _colon_pairs(names: str, paths: str) -> dict[str, str]:
    left = [item for item in names.split(":") if item]
    right = [item for item in paths.split(":") if item]
    if len(left) != len(right):
        raise SystemExit("CDM_IR_PIPE_PROJECTS and CDM_IR_PIPE_CAD_IRS must have the same length")
    return dict(zip(left, right))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "targets",
        nargs="*",
        default=[],
        help="mep and/or negative (default: both)",
    )
    parser.add_argument(
        "--project",
        action="append",
        default=[],
        help="Project id (repeatable). Example: Y-7-plumbing",
    )
    parser.add_argument(
        "--cad-ir",
        action="append",
        default=[],
        help="CAD-IR root aligned with --project (repeatable)",
    )
    parser.add_argument("--negative-project", default=os.environ.get("CDM_IR_NEGATIVE_PROJECT", ""))
    parser.add_argument("--negative-cad-ir", default=os.environ.get("CDM_IR_NEGATIVE_CAD_IR", ""))
    args = parser.parse_args(argv)
    targets = set(args.targets) or {"mep", "negative"}
    projects: dict[str, str] = {}
    if args.project or args.cad_ir:
        if len(args.project) != len(args.cad_ir):
            raise SystemExit("each --project needs a matching --cad-ir")
        projects = dict(zip(args.project, args.cad_ir))
    elif os.environ.get("CDM_IR_PIPE_PROJECTS") and os.environ.get("CDM_IR_PIPE_CAD_IRS"):
        projects = _colon_pairs(os.environ["CDM_IR_PIPE_PROJECTS"], os.environ["CDM_IR_PIPE_CAD_IRS"])
    if "mep" in targets:
        run_mep_projects(projects)
    if "negative" in targets:
        if not args.negative_project or not args.negative_cad_ir:
            raise SystemExit(
                "negative control needs --negative-project/--negative-cad-ir "
                "or CDM_IR_NEGATIVE_PROJECT / CDM_IR_NEGATIVE_CAD_IR"
            )
        run_negative_control(args.negative_project, args.negative_cad_ir)


if __name__ == "__main__":
    main()
