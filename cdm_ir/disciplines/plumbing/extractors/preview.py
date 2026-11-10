"""干管段 → 效果展示器：只交已写出的管段，不交管线号。"""

from __future__ import annotations

from typing import Any, Mapping

from cdm_ir.disciplines.common.preview import as_xy, identity_of, records_of
from cdm_ir.spatial.preview_geometry import PreviewSegment, PreviewShape

PIPE_RUN_KINDS = (
    "pipe_run",
    "water_supply",
    "drainage",
    "fire_hydrant",
    "sprinkler",
)


def pipe_run_preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    """每条已提取干管一条世界坐标线段。不交管线号。"""

    del sheet
    shapes: list[PreviewShape] = []
    for record in records_of(observation, PIPE_RUN_KINDS):
        line = _run_segment(record)
        if line is None:
            continue
        role = str(record.get("candidate_kind") or "pipe_run")
        shapes.append(PreviewSegment(start=line[0], end=line[1], role=role))
    return shapes


def _run_segment(
    record: Mapping[str, Any],
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    identity = identity_of(record)
    start = as_xy(identity.get("start") or record.get("start"))
    end = as_xy(identity.get("end") or record.get("end"))
    if start is None or end is None:
        return None
    return (start, end)
