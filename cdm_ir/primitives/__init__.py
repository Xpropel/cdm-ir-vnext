"""几何/标注原语层：只依赖 cdm_ir.core，不依赖任何业务层。

spatial（L3 骨架）与 observations（L3/L4 装配）都要用的原语放这里，
消除两层互相引用。规则本体不变，只是搬家：

- leaders：ViewLine、引线/指示路径几何、文字尺度容差、拓扑签名；
- annotation_analyzer：头尾极性、本页型共识、一字一路配对；
- view_collect：视图内文字与短路径的收集（唯一实现）。
"""

from .coords import (
    DEFAULT_SHEET_SCALE,
    paper_diameter_mm,
    parse_sheet_scale,
    sheet_box_to_world,
    world_box_to_sheet,
    world_to_paper,
)
from .leaders import ViewLine

__all__ = [
    "DEFAULT_SHEET_SCALE",
    "ViewLine",
    "paper_diameter_mm",
    "parse_sheet_scale",
    "sheet_box_to_world",
    "world_box_to_sheet",
    "world_to_paper",
]
