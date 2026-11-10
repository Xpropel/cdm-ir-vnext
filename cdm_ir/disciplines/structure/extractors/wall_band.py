"""结构墙厚带提取器（平行双线，不是房间空框，也不是梁平法双线）。

与梁带共用 ``beam.pair_beam_runs`` 几何模板，只换间距语义：
墙厚带 80–600 mm，且沿走向明显长于墙厚。图层名不是身份。

禁止：在 ``beam_plan`` 上跑本规则把梁当墙；按 ``WALL`` / ``A-WALL``
认墙；把封闭虚线四边形当成墙。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.structure.extractors.beam import (
    BeamRun,
    ViewLine,
    is_plan_member_line,
    pair_beam_runs,
    run_evidence_refs,
)

RULE_ID = "wall_band"
#: 只在墙平面跑。梁平法双线不是墙。
PLAN_VIEW_TYPES = frozenset({"wall_plan"})

#: 墙厚带。再宽就是房间或图框，不是墙身。
MIN_THICKNESS = 80.0
MAX_THICKNESS = 600.0
#: 墙身沿走向必须明显长于墙厚，否则是柱墩或符号。
MIN_LENGTH_RATIO = 2.0
MIN_LENGTH = 400.0


@dataclass(frozen=True)
class WallBand:
    """规则命中的一道墙厚带：平行双线夹出的厚度。"""

    run: BeamRun
    thickness: float
    evidence_refs: tuple[str, ...]
    basis: str = RULE_ID

    def as_record(self) -> dict[str, Any]:
        return {
            "kind": RULE_ID,
            "thickness": self.thickness,
            "orientation": self.run.orientation,
            "center": self.run.midpoint,
            "extent": list(self.run.extent),
            "basis": self.basis,
            "evidence_refs": list(self.evidence_refs),
        }


def identify_wall_bands(
    lines: Sequence[ViewLine],
    *,
    min_width: float = MIN_THICKNESS,
    max_width: float = MAX_THICKNESS,
) -> list[WallBand]:
    """执行墙厚带规则。单线、不平行、超厚带、短于墙厚比，都不成立。"""

    runs, _diagnostics = pair_beam_runs(
        lines,
        min_width=min_width,
        max_width=max_width,
    )
    found: list[WallBand] = []
    for run in runs:
        length = run.extent[1] - run.extent[0]
        if length < max(MIN_LENGTH, MIN_LENGTH_RATIO * run.width):
            continue
        found.append(
            WallBand(
                run=run,
                thickness=run.width,
                evidence_refs=run_evidence_refs(run),
            )
        )
    found.sort(key=lambda item: (item.run.orientation, item.run.center))
    return found

MANIFEST = {
    "id": "structure_wall_band_extractor",
    "title": "结构墙厚带提取器",
    "discipline": "structure",
    "grammar_layer": "gb_linework",
    "grammar_layers": ("gb_linework",),
    "depends_on": ("beam_extractor",),
    "consumes": ("beam_extractor",),
    "emits": "wall_band",
    "emits_artifact": "candidate_kind=wall_band",
    "code_paths": ("cdm_ir/disciplines/structure/extractors/wall_band.py",),
    "overlay": "wall_band_overlay_items",
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "identify_wall_bands",
}

def _wall_candidates(
    *,
    drawing_number: str,
    context: Mapping[str, Any],
    observation: Mapping[str, Any],
    revision_key: str,
    grid_index: Mapping[str, Any],
    coordinate_frame_ref: str,
    **shared: Any,
) -> list[dict[str, Any]]:
    """墙平面：平行双线墙厚带。不在梁平法页跑，避免把梁当墙。"""
    from cdm_ir.observations import candidates as _c
    _view_matrix = _c._view_matrix
    _view_lines = _c._view_lines
    _line_geometry_refs = _c._line_geometry_refs
    _ordered_refs = _c._ordered_refs
    _digest = _c._digest
    _clean = _c._clean


    WALL_BAND = RULE_ID

    matrix = _view_matrix(grid_index, drawing_number)
    lines = _view_lines(
        context=context,
        matrix=matrix,
        layer_predicate=is_plan_member_line,
        revision_key=revision_key,
        grid_index=grid_index,
        coordinate_frame_ref=coordinate_frame_ref,
        include_open_polylines=True,
        **shared,
    )
    bands = identify_wall_bands(lines)
    result: list[dict[str, Any]] = []
    for band in bands:
        run = band.run
        line_refs = _line_geometry_refs(run.lines)
        evidence_refs = _ordered_refs(
            (
                *(ref["source_record_id"] for ref in line_refs),
                *(ref["occurrence_id"] for ref in line_refs),
                *band.evidence_refs,
            )
        )
        if not any(str(ref).startswith("source-record:") for ref in evidence_refs):
            continue
        candidate_id = (
            f"candidate-group:{revision_key}:{drawing_number.lower()}:wall-band:"
            f"{_digest(run.run_key())}"
        )
        result.append(
            {
                "schema_version": "0.1.0",
                "object_type": "CandidateGroup",
                "candidate_group_id": candidate_id,
                "revision": 1,
                "candidate_kind": "wall_band",
                "observation_ref": observation["observation_id"],
                "sheet_ref": context["sheet_id"],
                "view_ref": context["view_id"],
                "bbox": [_clean(value) for value in run.band_bbox],
                "center": [_clean(run.midpoint[0]), _clean(run.midpoint[1]), 0.0],
                "geometry_refs": line_refs,
                "evidence_refs": list(evidence_refs),
                "wall_thickness_mm": _clean(band.thickness),
                "recognition_basis": {
                    "method": WALL_BAND,
                    "layer_as_hard_gate": False,
                    "double_line_width": _clean(run.width),
                },
                "status": "evidence_anchored_candidate",
            }
        )
    return result


def preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[Any]:
    """给效果展示器：每道已提取墙厚带一个世界坐标矩形。不交墙身编号。"""

    from cdm_ir.disciplines.structure.extractors.preview import wall_band_preview_geometry

    return wall_band_preview_geometry(observation, sheet=sheet)
