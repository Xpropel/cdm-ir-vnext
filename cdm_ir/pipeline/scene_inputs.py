"""Profile-driven scene_inputs orchestrator.

Dispatches existing builders (vertical_system, L6, L7, opening_height,
solid_objects). Does not reimplement extrusion. Writes an honest
``components/scene_inputs/summary.json`` per root, then publishes
3D_Shower shards via ``build_projects_scene(emit_shards=True)``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.pipeline.context import PROJECT_ROOT, load_workspace_payload
from cdm_ir.pipeline.units import GROUPS


SCENE_INPUT_UNITS = GROUPS["scene_inputs"]
SOLID_REL = Path("components") / "solid_objects" / "observations.jsonl"
VERTICAL_REL = Path("components") / "vertical_system" / "observations.json"
SUMMARY_REL = Path("components") / "scene_inputs" / "summary.json"
CANDIDATES_REL = Path("spatial-observations") / "candidate_groups.jsonl"
OBSERVATIONS_REL = Path("spatial-observations") / "observations.jsonl"
BUILDING_MODEL_REL = Path("building-model") / "building_objects.jsonl"
FAMILY_KEYS = (
    "wall_leaf",
    "door_void",
    "window_void",
    "beam",
    "column",
    "slab",
)


def load_scene_profile(
    path: str | Path | None = None,
    *,
    repo_root: str | Path | None = None,
) -> dict[str, Any]:
    """Load a live-gate style profile. Relative paths resolve against repo_root."""

    base = Path(repo_root or PROJECT_ROOT).expanduser().resolve()
    chosen = str(path or os.environ.get("CDM_IR_LIVE_PROFILE") or "").strip()
    if not chosen:
        raise ValueError("profile path is required (pass --profile or CDM_IR_LIVE_PROFILE)")
    profile_path = Path(chosen).expanduser()
    if not profile_path.is_absolute():
        profile_path = (base / profile_path).resolve()
    else:
        profile_path = profile_path.resolve()
    payload = json.loads(profile_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"profile root is not an object: {profile_path}")
    roots = os.environ.get("CDM_IR_LIVE_PROJECT_ROOTS", "").strip()
    if roots:
        payload["project_roots"] = [item.strip() for item in roots.split(":") if item.strip()]
    payload["_profile_path"] = str(profile_path)
    payload["_repo_root"] = str(base)
    return payload


def resolve_project_roots(
    profile: Mapping[str, Any],
    *,
    repo_root: str | Path | None = None,
) -> list[Path]:
    base = Path(repo_root or profile.get("_repo_root") or PROJECT_ROOT).expanduser().resolve()
    found: list[Path] = []
    for raw in profile.get("project_roots") or ():
        path = Path(str(raw)).expanduser()
        resolved = path if path.is_absolute() else (base / path).resolve()
        found.append(resolved)
    return found


def resolve_outputs_root(
    profile: Mapping[str, Any],
    *,
    repo_root: str | Path | None = None,
) -> Path:
    base = Path(repo_root or profile.get("_repo_root") or PROJECT_ROOT).expanduser().resolve()
    shower = profile.get("shower_root")
    if shower:
        path = Path(str(shower)).expanduser()
        shower_path = path if path.is_absolute() else (base / path).resolve()
        return shower_path.parent
    raw = profile.get("outputs_root") or "outputs"
    path = Path(str(raw)).expanduser()
    return path if path.is_absolute() else (base / path).resolve()


def root_discipline(project_root: str | Path) -> str:
    stored = load_workspace_payload(project_root)
    raw = stored.get("disciplines")
    if isinstance(raw, list) and raw:
        token = str(raw[0] or "").strip()
        if token == "structural":
            return "structure"
        if token:
            return token
    return "structure"


def dispatch_project_root(
    project_root: str | Path,
    *,
    discipline: str | None = None,
) -> dict[str, Any]:
    """Run existing scene_inputs builders for one root. Never invents storeys."""

    root = Path(project_root).expanduser().resolve()
    kind = discipline or root_discipline(root)
    ran: list[str] = []
    omissions: list[dict[str, str]] = []
    results: dict[str, Any] = {}

    from cdm_ir.extractors.common.vertical_system import run_project_vertical_system

    vertical = run_project_vertical_system(root)
    ran.append("vertical_system")
    results["vertical_system"] = vertical
    if str(vertical.get("status") or "") == "empty" or int(vertical.get("storey_count") or 0) == 0:
        omissions.append(
            {
                "reason": "vertical_system_empty",
                "detail": "no storey-height evidence; no storey fabricated",
            }
        )

    rebuild = (root / OBSERVATIONS_REL).is_file()
    have_solids = _nonempty_solids(root)
    if rebuild:
        results["L6_building_model"] = _run_l6(root)
        ran.append("L6_building_model")
        if kind == "structure":
            results["L7_geometry"] = _run_l7(root)
            ran.append("L7_geometry")
        if kind == "architecture":
            opening = _run_opening_height(root)
            if opening.get("omission"):
                omissions.append(opening["omission"])
            else:
                ran.append("opening_height")
            results["opening_height"] = opening.get("result") or opening
            _dispatch_architecture_solids(root, ran, omissions, results)
    elif kind == "architecture" and not have_solids:
        _dispatch_architecture_solids(root, ran, omissions, results)
    elif kind == "structure" and not have_solids and (root / BUILDING_MODEL_REL).is_file():
        results["L7_geometry"] = _run_l7(root)
        ran.append("L7_geometry")
    elif not have_solids:
        if kind == "architecture":
            _dispatch_architecture_solids(root, ran, omissions, results)
        else:
            omissions.append(
                {
                    "reason": "solid_objects_empty",
                    "detail": "structure root has no L6/L7 inputs and no solid file",
                }
            )

    storey_count, storey_ids = _storey_stats(root)
    solid_count, family_counts = _solid_stats(root)
    solids_path = root / SOLID_REL
    solids_ok = solids_path.is_file() and solid_count > 0
    summary = {
        "schema_version": "0.1.0",
        "package_kind": "cdm-ir-scene-inputs-summary",
        "project_root": str(root),
        "discipline": kind,
        "ran": ran,
        "omissions": omissions,
        "storey_count": storey_count,
        "storey_ids": storey_ids,
        "solid_count": solid_count,
        "family_counts": family_counts,
        "solids_ok": solids_ok,
        "units": list(SCENE_INPUT_UNITS),
        "builder_results": {
            key: _jsonable(value) for key, value in results.items()
        },
    }
    _write_summary(root, summary)
    return summary


def run_scene_inputs(
    profile: str | Path | Mapping[str, Any],
    *,
    repo_root: str | Path | None = None,
    emit_shards: bool = True,
    emit_local_scenes: bool = True,
) -> dict[str, Any]:
    payload = (
        dict(profile)
        if isinstance(profile, Mapping)
        else load_scene_profile(profile, repo_root=repo_root)
    )
    roots = resolve_project_roots(payload, repo_root=repo_root)
    if not roots:
        raise ValueError("profile has no project_roots")
    summaries: list[dict[str, Any]] = []
    failed: list[str] = []
    for root in roots:
        if not root.is_dir():
            failed.append(str(root))
            summaries.append(
                {
                    "project_root": str(root),
                    "solids_ok": False,
                    "omissions": [
                        {"reason": "project_root_missing", "detail": str(root)}
                    ],
                }
            )
            continue
        summary = dispatch_project_root(root)
        summaries.append(summary)
        if not summary.get("solids_ok"):
            failed.append(str(root))

    scene: dict[str, Any] | None = None
    ready = [Path(item["project_root"]) for item in summaries if item.get("solids_ok")]
    if ready and not failed:
        from cdm_ir.preview.shower3d_project import build_projects_scene
        from cdm_ir.preview.shower3d_scene import SceneRequest

        ready.sort(key=lambda item: item.name)
        refs = tuple(item.name for item in ready)
        result = build_projects_scene(
            project_roots=ready,
            request=SceneRequest(project_refs=refs, scope="project"),
            outputs_root=resolve_outputs_root(payload, repo_root=repo_root),
            emit_shards=emit_shards,
            emit_local_scenes=emit_local_scenes,
            sample_clips=tuple(payload.get("sample_clips") or ()),
            required_families=tuple(payload.get("required_families") or FAMILY_KEYS),
        )
        scene = {
            "scene_id": result.bundle.scene_id,
            "object_count": len(result.bundle.objects),
            "outputs_root": str(resolve_outputs_root(payload, repo_root=repo_root)),
        }
    return {
        "profile": payload.get("_profile_path"),
        "roots": [str(item) for item in roots],
        "summaries": summaries,
        "failed_roots": failed,
        "scene": scene,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m cdm_ir.pipeline.scene_inputs",
        description=(
            "Dispatch existing scene_inputs builders per profile root, "
            "then publish 3D_Shower shards. Does not invent storeys or 900 mm sills."
        ),
    )
    parser.add_argument(
        "--profile",
        required=True,
        help="live-gate JSON (project_roots + shower_root), e.g. examples/Y-7/live_gate.json",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        help="resolve relative profile paths against this directory (default: repo root)",
    )
    parser.add_argument(
        "--with-local-scenes",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="publish one complete local scene per family plus profile sample_clips",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        report = run_scene_inputs(
            args.profile,
            repo_root=args.repo_root,
            emit_local_scenes=bool(args.with_local_scenes),
        )
    except (OSError, ValueError, json.JSONDecodeError, KeyError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(_jsonable(report), ensure_ascii=False, indent=2))
    if report.get("failed_roots"):
        return 1
    return 0


def _run_l6(root: Path) -> dict[str, Any]:
    from cdm_ir.model.builder import build_building_model

    return build_building_model(
        spatial_observations_dir=root / "spatial-observations",
        assertions_dir=root / "assertion-resolution",
        output_dir=root / "building-model",
        knowledge_dir=root / "knowledge",
    )


def _run_l7(root: Path) -> dict[str, Any]:
    from cdm_ir.geometry.builder import build_parametric_geometry

    return build_parametric_geometry(
        building_model_dir=root / "building-model",
        output_dir=root / "geometry",
        knowledge_dir=root / "knowledge",
        assertion_resolution_dir=root / "assertion-resolution",
    )


def _dispatch_architecture_solids(
    root: Path,
    ran: list[str],
    omissions: list[dict[str, str]],
    results: dict[str, Any],
) -> None:
    from cdm_ir.solids.project import run_project_solid_objects

    if not (root / CANDIDATES_REL).is_file():
        omissions.append(
            {
                "reason": "candidate_groups_missing",
                "detail": "solid_objects skipped; no empty file written",
            }
        )
        results["solid_objects"] = None
        return
    solids = run_project_solid_objects(root)
    results["solid_objects"] = solids
    if solids is None:
        omissions.append(
            {
                "reason": "solid_objects_empty",
                "detail": "no selected wall solids; empty file not written",
            }
        )
        return
    ran.append("solid_objects")


def _nonempty_solids(root: Path) -> bool:
    path = root / SOLID_REL
    if not path.is_file():
        return False
    try:
        return bool(path.read_text(encoding="utf-8").strip())
    except OSError:
        return False


def _run_opening_height(root: Path) -> dict[str, Any]:
    from cdm_ir.disciplines.architecture.extractors.opening_height import (
        run_project_opening_height,
    )

    try:
        return {"result": run_project_opening_height(root)}
    except FileNotFoundError as error:
        return {
            "omission": {
                "reason": "opening_height_inputs_missing",
                "detail": str(error),
            }
        }


def _storey_stats(root: Path) -> tuple[int, list[str]]:
    path = root / VERTICAL_REL
    if not path.is_file():
        return 0, []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0, []
    ids: list[str] = []
    for item in (payload.get("storeys") or ()) if isinstance(payload, dict) else ():
        if not isinstance(item, dict):
            continue
        token = str(item.get("storey_id") or "").strip()
        if token:
            ids.append(token)
    return len(ids), ids


def _solid_stats(root: Path) -> tuple[int, dict[str, int]]:
    path = root / SOLID_REL
    counts = {key: 0 for key in FAMILY_KEYS}
    if not path.is_file():
        return 0, counts
    total = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            row = json.loads(text)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        total += 1
        kind = str(row.get("solid_type") or "")
        if kind in counts:
            counts[kind] += 1
    return total, counts


def _write_summary(root: Path, summary: Mapping[str, Any]) -> None:
    folder = root / SUMMARY_REL.parent
    folder.mkdir(parents=True, exist_ok=True)
    (root / SUMMARY_REL).write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _jsonable(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


if __name__ == "__main__":
    raise SystemExit(main())
