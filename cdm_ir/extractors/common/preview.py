"""索引圈 → 效果展示器：只交已写出的圆心和半径。"""

from __future__ import annotations

from typing import Any, Mapping

from cdm_ir.disciplines.common.preview import as_xy, identity_of, records_of
from cdm_ir.evidence.compat import canonical_circle_radius
from cdm_ir.spatial.preview_geometry import PreviewDisk, PreviewShape


def index_bubble_preview_geometry(
    observation: Mapping[str, Any],
    *,
    sheet: Mapping[str, Any] | None = None,
) -> list[PreviewShape]:
    """每个已提取索引圈一个世界坐标圆。不交圈内编号。"""

    del sheet
    shapes: list[PreviewShape] = []
    for record in records_of(observation, ("index_bubble",)):
        identity = identity_of(record)
        center = as_xy(identity.get("center") or record.get("center"))
        radius = canonical_circle_radius(record)
        if center is None or radius is None or radius <= 0:
            continue
        shapes.append(PreviewDisk(center=center, radius=radius, role="index_bubble"))
    return shapes
