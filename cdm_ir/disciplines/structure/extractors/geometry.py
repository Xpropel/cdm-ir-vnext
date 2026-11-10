"""结构提取器共享几何类型。

``ViewLine`` 原语在 ``cdm_ir.primitives.leaders``；``BeamRun`` / 双线配对
几何只在 ``beam.py`` 有一份实现。本模块再导出，禁止复制 ``pair_beam_runs``。
"""

from __future__ import annotations

from cdm_ir.disciplines.structure.extractors.beam import (
    BEAM_BAND_RULE_ID,
    BeamRun,
    LeaderBinding,
    PingfaGroup,
    ViewLine,
    attach_run_face_lines,
    beam_edge_records,
    is_beam_edge_layer,
    is_plan_member_line,
    line_ref_tokens,
    lines_on_rect_boundary,
    run_evidence_refs,
)
from cdm_ir.primitives.leaders import ViewLine as _PrimitiveViewLine

assert ViewLine is _PrimitiveViewLine

__all__ = [
    "BEAM_BAND_RULE_ID",
    "BeamRun",
    "LeaderBinding",
    "PingfaGroup",
    "ViewLine",
    "attach_run_face_lines",
    "beam_edge_records",
    "is_beam_edge_layer",
    "is_plan_member_line",
    "line_ref_tokens",
    "lines_on_rect_boundary",
    "run_evidence_refs",
]
