"""结构专业候选入口。身份实现在 extractors；L3 编排仍走 observations.candidates。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.observations.candidates import build_candidate_groups


def collect_candidate_groups(
    *,
    cad_ir_root: str | Path,
    revision_key: str,
    contexts: Sequence[Mapping[str, Any]],
    observations: Sequence[Mapping[str, Any]],
    coordinate_frame_ref: str,
    grid_index: Mapping[str, Any],
    knowledge_dir: str | Path | None = None,
    annotation_extraction_dir: str | Path | None = None,
    dimension_extraction_dir: str | Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    return build_candidate_groups(
        cad_ir_root=cad_ir_root,
        revision_key=revision_key,
        contexts=contexts,
        observations=observations,
        coordinate_frame_ref=coordinate_frame_ref,
        grid_index=grid_index,
        knowledge_dir=knowledge_dir,
        annotation_extraction_dir=annotation_extraction_dir,
        dimension_extraction_dir=dimension_extraction_dir,
    )


def collect_candidates(**payload: Any) -> list[dict[str, Any]]:
    """登记入口：无 CAD-IR 或无页上下文则空表；有证据时只回 groups。"""

    cad_ir_root = payload.get("cad_ir_root")
    contexts = payload.get("contexts")
    if not cad_ir_root or not contexts:
        return []
    groups, _labels = collect_candidate_groups(
        cad_ir_root=cad_ir_root,
        revision_key=str(payload.get("revision_key") or "unknown"),
        contexts=contexts,
        observations=payload.get("observations") or (),
        coordinate_frame_ref=str(payload.get("coordinate_frame_ref") or "unknown"),
        grid_index=payload.get("grid_index") or {},
        knowledge_dir=payload.get("knowledge_dir"),
        annotation_extraction_dir=payload.get("annotation_extraction_dir"),
        dimension_extraction_dir=payload.get("dimension_extraction_dir"),
    )
    return list(groups)
