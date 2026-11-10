"""2D_shower（效果展示器）：原图可出图底图 + 提取器叠层。不进识别通道，不进默认管线。

3D_Shower 是本地 Canvas SceneBundle 回放（``outputs/3D_Shower/``，旧名查看器），
由 ``python -m cdm_ir.preview.shower3d build`` 写出，不是 Three.js，也不是 Kahn 单元。

``python -m cdm_ir preview --underlay-only`` 写 2D_shower 整页到
``outputs/<project>/previews/{id}.png``（不读提取观察、不叠层）。
``--geometry PATH.json`` 只画工作集实体，PNG 写在 JSON 旁。
``--only UNIT`` 把该提取器的统一 overlay primitives 叠到
``components/<unit>/previews/{drawing}-{unit}.png``。

Later extractors import config + underlay + overlay hook; do not copy dimension colors::

    from cdm_ir.preview import (
        ExtractorPalette,
        OverlayItem,
        PresenterStyle,
        collect_sheet_underlay,
        collect_underlay_from_working_set,
        draw_overlay,
        draw_sheet_underlay,
        draw_working_set,
        open_sheet_figure,
        add_title,
        render_working_set,
        save_png,
        working_set_view_bbox,
    )

    style = PresenterStyle()  # ink=#4a4a4a, paper=white, font_color defaults to ink
    underlay = collect_sheet_underlay(facts, frame_bbox=frame, entities=entities, raw_records=raw)
    fig, axis = open_sheet_figure(frame, style=style)
    draw_sheet_underlay(axis, underlay, style)          # base PNG: geometry=ink, glyphs=font_color
    draw_overlay(axis, my_items, style)                 # overlay PNG only; never call from underlay
    add_title(axis, frame, heading, style=style)
    save_png(fig, path, style=style, flatten_gray=True) # underlay: gray AA, contrast 1.5
"""

from cdm_ir.preview.frame import add_legend, add_title, open_sheet_figure, save_png
from cdm_ir.preview.overlay import ExtractorPalette, OverlayItem, draw_overlay
from cdm_ir.preview.sheet_underlay import (
    collect_sheet_underlay,
    collect_underlay_from_working_set,
    draw_sheet_underlay,
    working_set_view_bbox,
)
from cdm_ir.preview.shower import draw_working_set, preview_geometry_file, render_working_set
from cdm_ir.preview.style import INK, PAPER, PresenterStyle

_SHOWER3D_EXPORTS = {
    "SHOWER_3D_ALIASES",
    "SHOWER_3D_DIRNAME",
    "resolve_shower_3d_dir",
    "shower_3d_dir",
}


def __getattr__(name):
    """Lazy-load CLI exports so ``python -m ...shower3d`` is warning-free."""

    if name not in _SHOWER3D_EXPORTS:
        raise AttributeError(name)
    from cdm_ir.preview import shower3d

    return getattr(shower3d, name)

__all__ = [
    "INK",
    "PAPER",
    "ExtractorPalette",
    "OverlayItem",
    "PresenterStyle",
    "add_legend",
    "add_title",
    "collect_sheet_underlay",
    "collect_underlay_from_working_set",
    "draw_overlay",
    "draw_sheet_underlay",
    "draw_working_set",
    "open_sheet_figure",
    "preview_geometry_file",
    "render_working_set",
    "resolve_shower_3d_dir",
    "save_png",
    "shower_3d_dir",
    "SHOWER_3D_ALIASES",
    "SHOWER_3D_DIRNAME",
    "working_set_view_bbox",
]
