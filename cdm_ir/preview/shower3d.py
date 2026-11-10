"""3D_Shower：正式场景构建入口。不进识别通道、不进默认管线。

产物目录 ``outputs/3D_Shower/``。旧名 ``查看器`` 只作别名，读产物时仍认。
构建：``python -m cdm_ir.preview.shower3d build --project-root ...``。
单对象：``python -m cdm_ir.preview.shower3d show --project-root ... --solid-id ...``。
页→层只读 ``vertical_system``；禁止图名猜层、最近对象绑定和单位默认。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

SHOWER_3D_DIRNAME = "3D_Shower"
SHOWER_3D_LEGACY_DIRNAME = "查看器"
SHOWER_3D_ALIASES = ("查看器", "3d_shower", "3D_Shower")
DEFAULT_OUTPUTS_ROOT = Path(__file__).resolve().parents[2] / "outputs"


def shower_3d_dir(outputs_root: str | Path) -> Path:
    return Path(outputs_root) / SHOWER_3D_DIRNAME


def resolve_shower_3d_dir(outputs_root: str | Path) -> Path:
    """写用新名；读时若只有旧目录则回退。"""

    preferred = shower_3d_dir(outputs_root)
    legacy = Path(outputs_root) / SHOWER_3D_LEGACY_DIRNAME
    if preferred.is_dir() or not legacy.is_dir():
        return preferred
    return legacy


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m cdm_ir.preview.shower3d",
        description="从一个或多个正式 CDM 项目制品构建离线 3D_Shower。",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="读取 solid_objects 并发布场景与 Web 产品")
    build.add_argument(
        "--project-root",
        action="append",
        type=Path,
        required=True,
        help="outputs/<project> 项目根；建筑与结构可重复传入",
    )
    build.add_argument(
        "--scope",
        default="project",
        help="canonical SceneScope token, or global (alias of project) / objects",
    )
    build.add_argument(
        "--discipline",
        action="append",
        choices=("architecture", "structure", "electrical", "hvac", "plumbing"),
        default=[],
    )
    build.add_argument("--extractor", action="append", default=[])
    build.add_argument("--solid-id", action="append", default=[])
    build.add_argument("--candidate-group-id", action="append", default=[])
    build.add_argument("--building-object-id", action="append", default=[])
    build.add_argument("--storey-ref", help="single storey token, e.g. storey:2")
    build.add_argument("--storey-from-ref")
    build.add_argument("--storey-to-ref")
    build.add_argument(
        "--emit-shards",
        action="store_true",
        help="write project, discipline, storey, and discipline+storey shards",
    )
    build.add_argument(
        "--with-local-scenes",
        action="store_true",
        help="also write one complete local scene per family (first traceable solid)",
    )
    build.add_argument("--outputs-root", type=Path, default=DEFAULT_OUTPUTS_ROOT)

    show = commands.add_parser("show", help="按精确稳定 ID 发布单个对象场景与 ObjectView3D")
    show.add_argument(
        "--project-root",
        action="append",
        type=Path,
        required=True,
        help="outputs/<project> 项目根；建筑与结构可重复传入",
    )
    show.add_argument("--solid-id")
    show.add_argument("--candidate-group-id")
    show.add_argument("--building-object-id")
    show.add_argument("--storey-from-ref")
    show.add_argument("--storey-to-ref")
    show.add_argument("--outputs-root", type=Path, default=DEFAULT_OUTPUTS_ROOT)

    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "show":
        return _run_show(args)
    if args.command != "build":
        parser.error(f"unsupported command: {args.command}")
    return _run_build(args)


def _run_build(args: argparse.Namespace) -> int:
    from cdm_ir.preview.shower3d_project import ProjectLoadError, build_projects_scene

    roots = tuple(path.expanduser().resolve() for path in args.project_root)
    try:
        request = _scene_request_from_build_args(args, roots)
        result = build_projects_scene(
            project_roots=roots,
            request=request,
            outputs_root=args.outputs_root.expanduser().resolve(),
            allow_empty=not request.is_object_scope(),
            emit_shards=bool(args.emit_shards),
            emit_local_scenes=bool(args.with_local_scenes),
        )
    except (ProjectLoadError, ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(_scene_summary(result), ensure_ascii=False, indent=2))
    return 0


def _scene_request_from_build_args(args: argparse.Namespace, roots: Sequence[Path]):
    from cdm_ir.preview.shower3d_scene import SceneRequest
    from cdm_ir.preview.shower3d_scope import (
        compose_scene_scope,
        is_storey_ref,
        parse_scene_scope,
    )

    raw_scope = str(args.scope or "project").strip()
    disciplines = tuple(item for item in (args.discipline or ()) if item)
    storey_ref = str(args.storey_ref).strip() if args.storey_ref else None
    storey_from = args.storey_from_ref
    storey_to = args.storey_to_ref
    solid_ids = tuple(args.solid_id or ())
    candidate_ids = tuple(args.candidate_group_id or ())
    building_ids = tuple(args.building_object_id or ())

    if storey_ref is not None and not is_storey_ref(storey_ref):
        raise ValueError(
            f"storey ref must match ^storey:[A-Za-z0-9._-]+$, not {storey_ref!r}"
        )
    if bool(storey_from) != bool(storey_to):
        raise ValueError("storey_from_ref and storey_to_ref must be supplied together")
    if storey_ref and storey_from and storey_to:
        if {storey_from, storey_to} != {storey_ref}:
            raise ValueError("conflicting --storey-ref and --storey-from-ref/--storey-to-ref")

    if raw_scope in {"global", "project"}:
        parsed_kind = "project"
        token_discipline = None
        token_storey = None
    elif raw_scope == "objects":
        if not (solid_ids or candidate_ids or building_ids):
            raise ValueError("objects scope requires at least one exact object id; use show")
        return SceneRequest(
            project_refs=tuple(path.name for path in roots),
            scope="objects",
            disciplines=disciplines,
            extractor_ids=tuple(args.extractor),
            solid_ids=solid_ids,
            candidate_group_ids=candidate_ids,
            building_object_ids=building_ids,
            storey_from_ref=storey_from or storey_ref,
            storey_to_ref=storey_to or storey_ref,
        )
    else:
        parsed = parse_scene_scope(raw_scope)
        parsed_kind = parsed.kind
        token_discipline = parsed.disciplines[0] if parsed.disciplines else None
        token_storey = parsed.storey_ref
        if parsed.kind == "object" and (solid_ids or candidate_ids or building_ids):
            namespace = parsed.object_namespace
            value = parsed.object_id
            listed = {
                "solid_id": solid_ids,
                "candidate_group_id": candidate_ids,
                "building_object_id": building_ids,
            }
            extra = [
                (key, item)
                for key, values in listed.items()
                for item in values
                if not (key == namespace and item == value)
            ]
            if extra:
                raise ValueError("conflicting --scope object token and object id flags")

    if token_discipline and disciplines and set(disciplines) != {token_discipline}:
        raise ValueError("conflicting --scope and --discipline")
    if token_discipline and not disciplines:
        disciplines = (token_discipline,)
    if token_storey and storey_ref and token_storey != storey_ref:
        raise ValueError("conflicting --scope and --storey-ref")
    if token_storey and storey_from and storey_to and {storey_from, storey_to} != {token_storey}:
        raise ValueError("conflicting --scope storey token and storey range")

    effective_storey = token_storey or storey_ref
    if effective_storey and not storey_from and not storey_to:
        storey_from = effective_storey
        storey_to = effective_storey

    if parsed_kind == "object":
        written = raw_scope
    elif len(disciplines) == 1 and effective_storey:
        written = compose_scene_scope(
            "discipline_storey",
            discipline=disciplines[0],
            storey_ref=effective_storey,
        )
    elif len(disciplines) == 1:
        written = compose_scene_scope("discipline", discipline=disciplines[0])
    elif effective_storey:
        written = compose_scene_scope("storey", storey_ref=effective_storey)
    else:
        written = "project"

    return SceneRequest(
        project_refs=tuple(path.name for path in roots),
        scope=written,
        disciplines=disciplines,
        extractor_ids=tuple(args.extractor),
        solid_ids=solid_ids,
        candidate_group_ids=candidate_ids,
        building_object_ids=building_ids,
        storey_from_ref=storey_from,
        storey_to_ref=storey_to,
    )


def _run_show(args: argparse.Namespace) -> int:
    from cdm_ir.preview.object_view3d import ObjectView3D, ObjectViewError, parse_object_ref
    from cdm_ir.preview.shower3d_project import ProjectLoadError, build_projects_scene
    from cdm_ir.preview.shower3d_scene import SceneRequest

    refs = {
        "solid_id": args.solid_id,
        "candidate_group_id": args.candidate_group_id,
        "building_object_id": args.building_object_id,
    }
    present = {key: value for key, value in refs.items() if value}
    if len(present) != 1:
        print(
            "error: show requires exactly one of --solid-id, "
            "--candidate-group-id, or --building-object-id",
            file=sys.stderr,
        )
        return 2

    roots = tuple(path.expanduser().resolve() for path in args.project_root)
    try:
        namespace, value = parse_object_ref(present)
        request_kwargs: dict = {
            "project_refs": tuple(path.name for path in roots),
            "scope": "objects",
            "storey_from_ref": args.storey_from_ref,
            "storey_to_ref": args.storey_to_ref,
        }
        if namespace == "solid_id":
            request_kwargs["solid_ids"] = (value,)
        elif namespace == "candidate_group_id":
            request_kwargs["candidate_group_ids"] = (value,)
        else:
            request_kwargs["building_object_ids"] = (value,)
        request = SceneRequest(**request_kwargs)
        result = build_projects_scene(
            project_roots=roots,
            request=request,
            outputs_root=args.outputs_root.expanduser().resolve(),
        )
    except (ProjectLoadError, ObjectViewError, ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if len(result.bundle.objects) != 1:
        print(
            "error: show resolved to "
            f"{len(result.bundle.objects)} objects; expected exactly one",
            file=sys.stderr,
        )
        return 2
    view = ObjectView3D(
        scene_object=result.bundle.objects[0],
        namespace=namespace,
        value=value,
        storey_range=(
            {
                "from_ref": args.storey_from_ref,
                "to_ref": args.storey_to_ref,
                "match": "overlap",
            }
            if args.storey_from_ref and args.storey_to_ref
            else None
        ),
    )
    payload = _scene_summary(result)
    payload["object_view"] = view.to_dict()
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _scene_summary(result) -> dict:
    web = result.web_package
    return {
        "scene_id": result.bundle.scene_id,
        "scope": result.bundle.request.scope,
        "scope_kind": result.bundle.request.scope_kind,
        "complete": result.bundle.complete,
        "objects": len(result.bundle.objects),
        "context_objects": len(result.bundle.context_objects),
        "omissions": len(result.bundle.omissions),
        "scene": str(result.scene_package.scene_path),
        "manifest": str(web.manifest_path) if web is not None else "",
        "index": str(web.index_path) if web is not None else "",
    }


if __name__ == "__main__":
    raise SystemExit(main())
