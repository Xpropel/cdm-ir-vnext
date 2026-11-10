"""Compose the default module graph into one CDM-IR project package."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from cdm_ir.documents.partition import raw_libredwg_candidates

from .context import RunContext
from .defaults import (
    DEFAULT_DWG_PATH,
    DEFAULT_LIBREDWG_CAD_IR_ROOT,
    DEFAULT_LIBREDWG_ROOT,
    DEFAULT_OBJECTARX_ROOT,
    DEFAULT_OUTPUT_ROOT,
    PROJECT_ROOT,
    SCHEMA_VERSION,
    require_env_path,
)
from .manifest import (
    capability_catalog as _capability_catalog,
    nested as _nested,
    project_manifest as _project_manifest,
    summary_of as _summary,
)
from .runner import run_pipeline


def build_project(
    dwg_path: str | Path | None = None,
    libredwg_root: str | Path | None = None,
    libredwg_cad_ir_root: str | Path | None = None,
    objectarx_root: str | Path | None = None,
    output_root: str | Path | None = None,
    *,
    building_name: str | None = None,
    use_llm: bool = True,
    incremental: bool = True,
) -> dict[str, Any]:
    """Compile the default module graph (L0–L8 plus extractors).

    Canonical records remain in their layer directories.  The same runner
    also serves ``--only`` / ``--modules`` / ``--from``.
    """

    ctx = RunContext(
        drawing=dwg_path if dwg_path is not None else require_env_path("CDM_IR_DWG_PATH"),
        libre_input=libredwg_root if libredwg_root is not None else require_env_path("CDM_IR_LIBREDWG_ROOT"),
        cad_ir_input=(
            libredwg_cad_ir_root
            if libredwg_cad_ir_root is not None
            else require_env_path("CDM_IR_CAD_IR_ROOT")
        ),
        objectarx_input=(
            objectarx_root if objectarx_root is not None else require_env_path("CDM_IR_OBJECTARX_ROOT")
        ),
        destination=output_root if output_root is not None else require_env_path("CDM_IR_OUTPUT_ROOT"),
        building_name=building_name or "未命名建筑",
        use_llm=use_llm,
        incremental=incremental,
    )
    report = run_pipeline(ctx, run_all=True)
    if report.project_manifest is None:
        raise RuntimeError("全量组合未写出项目清单；请检查上游模块是否都有产物")
    return report.project_manifest


def _raw_libredwg_paths(libre_input: Path, cad_ir_input: Path) -> tuple[Path, ...]:
    """Files that L2 document/sheet stages read outside CAD-IR and typed facts."""

    return raw_libredwg_candidates(libre_input, cad_ir_input)


__all__ = [
    "DEFAULT_DWG_PATH",
    "DEFAULT_LIBREDWG_CAD_IR_ROOT",
    "DEFAULT_LIBREDWG_ROOT",
    "DEFAULT_OBJECTARX_ROOT",
    "DEFAULT_OUTPUT_ROOT",
    "PROJECT_ROOT",
    "SCHEMA_VERSION",
    "build_project",
    "_raw_libredwg_paths",
    "_capability_catalog",
    "_nested",
    "_project_manifest",
    "_summary",
]
