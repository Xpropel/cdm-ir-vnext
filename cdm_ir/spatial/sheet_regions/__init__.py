"""区域提取器：YOLO 闸门出纸面框。进全量管线。

临摹 PNG 上检出 主体 / 表格 / 说明 / 图签 / 详图，落到图框归一纸面毫米。
YOLO 只钉位置，不赋构件身份，不就近绑字。图名闸门留给标注提取器。
"""

from .builder import (
    TITLE_SKIP_MARKERS,
    blocked_title_marker,
    partition_sheet_regions,
    run_project_sheet_regions,
)
from .preview import preview_geometry

__all__ = [
    "TITLE_SKIP_MARKERS",
    "blocked_title_marker",
    "partition_sheet_regions",
    "preview_geometry",
    "run_project_sheet_regions",
]
