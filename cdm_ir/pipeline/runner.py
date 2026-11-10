"""Select and run pipeline units: one, a combination, or the full graph.

Full build, combined run, and single run all go through this runner.
``build_project`` is a thin composition of the default units.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from .context import RunContext, WORKSPACE_FILENAME, write_json
from .manifest import capability_catalog, project_manifest
from .stages import builder_for, code_paths_for, params_for
from .units import (
    PipelineUnit,
    default_pipeline_ids,
    expand_tokens,
    get_unit,
    required_dependencies,
    transitive_dependents,
)


class MissingUnitInputs(RuntimeError):
    """A selective run cannot start because an input directory is absent."""

    def __init__(
        self,
        unit_id: str,
        missing: Sequence[str],
        hint: str,
    ) -> None:
        self.unit_id = unit_id
        self.missing = tuple(missing)
        self.hint = hint
        super().__init__(
            f"{unit_id} 缺少输入 {', '.join(missing)}。{hint}"
        )


@dataclass
class Selection:
    mode: str
    requested: list[str]
    planned: list[str]
    forced: set[str]


@dataclass
class RunReport:
    mode: str
    requested: list[str]
    planned: list[str]
    executed: list[str] = field(default_factory=list)
    reused: list[str] = field(default_factory=list)
    skipped_unselected: list[str] = field(default_factory=list)
    results: dict[str, Any] = field(default_factory=dict)
    project_manifest: dict[str, Any] | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": "0.1.0",
            "package_kind": "cdm-ir-run-report",
            "mode": self.mode,
            "requested": self.requested,
            "planned": self.planned,
            "executed": self.executed,
            "reused": self.reused,
            "skipped_unselected": self.skipped_unselected,
        }


def resolve_selection(
    *,
    only: Sequence[str] | None = None,
    modules: Sequence[str] | None = None,
    from_unit: str | None = None,
    run_all: bool = False,
    with_deps: bool = False,
) -> Selection:
    flags = [bool(only), bool(modules), bool(from_unit), run_all]
    if sum(1 for flag in flags if flag) > 1:
        raise ValueError("只能选 --only / --modules / --from / --all 之一")
    if only:
        requested = expand_tokens(only)
        planned = (
            required_dependencies(requested) if with_deps else list(requested)
        )
        return Selection("only", requested, planned, set(requested))
    if modules:
        requested = expand_tokens(modules)
        planned = required_dependencies(requested)
        return Selection("modules", requested, planned, set(requested))
    if from_unit:
        requested = expand_tokens([from_unit])
        if len(requested) != 1:
            # group token: treat as modules-from-first plus dependents of each
            planned = list(requested)
            for unit_id in list(requested):
                for dep in transitive_dependents(unit_id):
                    if dep not in planned:
                        planned.append(dep)
            return Selection("from", requested, planned, set(planned))
        anchor = requested[0]
        planned = [anchor, *transitive_dependents(anchor)]
        return Selection("from", requested, planned, set(planned))
    return Selection("all", list(default_pipeline_ids()), list(default_pipeline_ids()), set())


def run_pipeline(
    ctx: RunContext,
    *,
    only: Sequence[str] | None = None,
    modules: Sequence[str] | None = None,
    from_unit: str | None = None,
    run_all: bool = False,
    with_deps: bool = False,
) -> RunReport:
    selection = resolve_selection(
        only=only,
        modules=modules,
        from_unit=from_unit,
        run_all=run_all,
        with_deps=with_deps,
    )
    if selection.mode == "only":
        _assert_inputs(ctx, selection.planned)
    state = ctx.state
    assert state is not None
    report = RunReport(
        mode=selection.mode,
        requested=selection.requested,
        planned=selection.planned,
        skipped_unselected=[
            unit_id
            for unit_id in default_pipeline_ids()
            if unit_id not in selection.planned
        ],
    )
    for unit_id in selection.planned:
        unit = get_unit(unit_id)
        force = (not ctx.incremental) or (unit_id in selection.forced)
        result, reused = _run_unit(ctx, unit, force=force)
        report.results[unit_id] = result
        if reused:
            report.reused.append(unit_id)
        else:
            report.executed.append(unit_id)

    if _all_default_results_present(ctx):
        report.project_manifest = _refresh_project_manifest(ctx)
    _write_workspace(ctx, report)
    write_json(ctx.destination / "run-report.json", report.to_json())
    state.save_hash_cache()
    return report


def _run_unit(
    ctx: RunContext,
    unit: PipelineUnit,
    *,
    force: bool,
) -> tuple[Any, bool]:
    state = ctx.state
    assert state is not None
    code = code_paths_for(ctx, unit.code_paths)
    if (
        not force
        and unit.id == "reading_knowledge"
        and _knowledge_is_current(ctx)
    ):
        preserved = state.result_of(unit.id) or _load_json(
            ctx.layer_dirs["knowledge"] / "manifest.json"
        )
        if preserved is not None:
            fingerprint = state.stage_fingerprint(
                code_paths=code,
                input_paths=ctx.input_paths(unit.input_keys),
                params=params_for(ctx, unit.param_keys),
            )
            state.remember(unit.id, preserved, fingerprint)
            print("[stage] reading_knowledge: reuse (preserve knowledge)", flush=True)
            return preserved, True
    previous_enabled = state.enabled
    if force:
        state.enabled = False
    try:
        result, reused = state.run_stage(
            unit.id,
            lambda: builder_for(unit.id)(ctx),
            code_paths=code,
            input_paths=ctx.input_paths(unit.input_keys),
            params=params_for(ctx, unit.param_keys),
            output_paths=_output_paths(ctx, unit),
        )
    finally:
        state.enabled = previous_enabled
    return result, reused


def _output_paths(ctx: RunContext, unit: PipelineUnit) -> tuple[Path, ...]:
    paths: list[Path] = []
    for key in unit.output_keys:
        path = ctx.layer_dirs.get(key)
        if path is None:
            continue
        paths.append(path)
    return tuple(paths)


def _assert_inputs(ctx: RunContext, unit_ids: Sequence[str]) -> None:
    for unit_id in unit_ids:
        unit = get_unit(unit_id)
        missing: list[str] = []
        for key in unit.input_keys:
            if key == "raw_libredwg":
                continue
            path = ctx.path_for(key)
            if path is None or not _usable_input(path, key):
                missing.append(key)
        if missing:
            deps = ", ".join(unit.depends_on) or "上游阶段"
            raise MissingUnitInputs(
                unit_id,
                missing,
                f"请先跑 --modules {unit_id}（会带上依赖 {deps}），或 --with-deps。",
            )


def _usable_input(path: Path, key: str) -> bool:
    if key in {"dwg", "libre", "cad_ir", "objectarx"}:
        return path.exists()
    if path.is_file():
        return True
    if not path.is_dir():
        return False
    try:
        return any(path.iterdir())
    except OSError:
        return False


def _stage_result(ctx: RunContext, name: str) -> Any | None:
    state = ctx.state
    return None if state is None else state.result_of(name)


def _all_default_results_present(ctx: RunContext) -> bool:
    return all(
        _stage_result(ctx, name) is not None for name in default_pipeline_ids()
    )


def _refresh_project_manifest(ctx: RunContext) -> dict[str, Any]:
    from cdm_ir.reading import finalize_reading_trace

    stage_manifests: dict[str, Any] = {}
    scope_binding_result = None
    for name in default_pipeline_ids():
        raw = _stage_result(ctx, name)
        if name == "L5_assertions" and isinstance(raw, dict) and "assertion_manifest" in raw:
            stage_manifests[name] = raw["assertion_manifest"]
            scope_binding_result = raw.get("scope_binding_result")
        else:
            stage_manifests[name] = raw
    spatial = stage_manifests.get("L3_L4_spatial_observations") or {}
    assertion = stage_manifests.get("L5_assertions") or {}
    model = stage_manifests.get("L6_building_model") or {}
    geometry = stage_manifests.get("L7_geometry") or {}
    context_manifest = stage_manifests.get("L8_context") or {}

    def _summary(manifest: Any) -> dict[str, Any]:
        if not isinstance(manifest, dict):
            return {}
        value = manifest.get("content_summary") or manifest.get("summary") or {}
        return value if isinstance(value, dict) else {}

    def _nested(value: dict[str, Any], first: str, second: str) -> Any:
        nested = value.get(first)
        return nested.get(second, 0) if isinstance(nested, dict) else 0

    finalize_reading_trace(
        ctx.layer_dirs["knowledge"],
        {
            "S3": {
                "layer": "L3_L4_spatial_observations",
                "level_elevation_resolution_status": _summary(spatial).get(
                    "level_elevation_resolution_status"
                ),
                "level_elevation_resolved_count": _summary(spatial).get(
                    "level_elevation_resolved_count"
                ),
            },
            "S4": {
                "layer": "L5_assertions",
                "assertions": _summary(assertion).get("assertions"),
                "conflicts": _summary(assertion).get("conflicts"),
                "scope_binding": (
                    {
                        "status": scope_binding_result.get("status"),
                        "rule_count": scope_binding_result.get("rule_count"),
                        "stats": scope_binding_result.get("stats"),
                        "llm_call_count": scope_binding_result.get(
                            "llm_call_count"
                        ),
                    }
                    if isinstance(scope_binding_result, dict)
                    else None
                ),
            },
            "S5": {
                "layer": "L6_building_model,L7_geometry",
                "building_objects": _nested(
                    _summary(model), "building_objects", "total"
                ),
                "parametric_geometries": _summary(geometry).get(
                    "parametric_geometries"
                ),
            },
            "S6": {
                "layer": "L8_context",
                "cards": _nested(_summary(context_manifest), "cards", "total"),
            },
        },
    )
    state = ctx.state
    reused = {
        name: state.fingerprint_of(name)
        for name in (state.reused_stages if state else [])
        if name in default_pipeline_ids()
    } if state else {}
    manifest = project_manifest(
        drawing=ctx.drawing,
        libre_input=ctx.libre_input,
        cad_ir_input=ctx.cad_ir_input,
        objectarx_input=ctx.objectarx_input,
        destination=ctx.destination,
        layer_dirs=ctx.layer_dirs,
        stage_manifests=stage_manifests,
        building_name=ctx.building_name,
        use_llm=ctx.use_llm,
        incremental=ctx.incremental,
        reused_fingerprints=reused,
        disciplines=ctx.disciplines,
    )
    write_json(ctx.destination / "manifest.json", manifest)
    write_json(
        ctx.destination / "capability_catalog.json",
        capability_catalog(stage_manifests),
    )
    return manifest


def _write_workspace(ctx: RunContext, report: RunReport) -> None:
    payload = ctx.to_workspace()
    payload["last_run"] = report.to_json()
    write_json(ctx.destination / WORKSPACE_FILENAME, payload)


def _knowledge_is_current(ctx: RunContext) -> bool:
    knowledge = ctx.layer_dirs["knowledge"] / "manifest.json"
    documents = ctx.layer_dirs["documents"]
    if not knowledge.is_file() or not documents.is_dir():
        return False
    try:
        knowledge_mtime = knowledge.stat().st_mtime
        doc_mtime = max(
            (
                path.stat().st_mtime
                for path in documents.rglob("*")
                if path.is_file()
            ),
            default=0.0,
        )
    except OSError:
        return False
    return doc_mtime <= knowledge_mtime + 2.0


def _load_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None
