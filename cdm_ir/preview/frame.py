"""开图、图名、图例、存 PNG。底图内容由 sheet_underlay 负责。"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from cdm_ir.preview.style import PresenterStyle, apply_presenter_rc, chinese_font

DEFAULT_SHEET_DPI = 600
DEFAULT_FIG_W = 16.54
DEFAULT_UNDERLAY_CONTRAST = 1.5


def open_sheet_figure(
    view_bbox: tuple[float, float, float, float],
    *,
    dpi: int = DEFAULT_SHEET_DPI,
    fig_w: float = DEFAULT_FIG_W,
    style: PresenterStyle | None = None,
):
    presenter = style or PresenterStyle()
    apply_presenter_rc(presenter)
    width = view_bbox[2] - view_bbox[0]
    height = view_bbox[3] - view_bbox[1]
    aspect = width / max(height, 1.0)
    width_in = fig_w if aspect >= 1 else fig_w * aspect
    height_in = width_in / aspect
    fig, axis = plt.subplots(figsize=(width_in, height_in), dpi=dpi)
    axis.set_xlim(view_bbox[0], view_bbox[2])
    axis.set_ylim(view_bbox[1], view_bbox[3])
    axis.set_aspect("equal")
    axis.axis("off")
    fig.subplots_adjust(left=0, right=1, bottom=0, top=1)
    fig.patch.set_facecolor(presenter.paper)
    axis.set_facecolor(presenter.paper)
    return fig, axis


def add_title(
    axis,
    view_bbox: tuple[float, float, float, float],
    text: str,
    *,
    size: float = 8.0,
    style: PresenterStyle | None = None,
) -> None:
    presenter = style or PresenterStyle()
    width = view_bbox[2] - view_bbox[0]
    height = view_bbox[3] - view_bbox[1]
    axis.text(
        view_bbox[0] + width * 0.01,
        view_bbox[3] - height * 0.018,
        text,
        fontproperties=chinese_font(size, light=True),
        color=presenter.resolved_font_color,
        zorder=12,
    )


def add_legend(
    axis,
    handles: Sequence,
    *,
    size: float = 8.0,
    style: PresenterStyle | None = None,
) -> None:
    presenter = style or PresenterStyle()
    legend = axis.legend(
        handles=list(handles),
        loc="lower left",
        framealpha=0.92,
        fontsize=size,
        prop=chinese_font(size, light=True),
        borderpad=0.6,
        handler_map=None,
        facecolor=presenter.paper,
        edgecolor=presenter.ink,
    )
    legend.set_zorder(12)
    for text in legend.get_texts():
        text.set_color(presenter.resolved_font_color)


def apply_underlay_look(
    gray,
    *,
    contrast: float = DEFAULT_UNDERLAY_CONTRAST,
):
    """临摹底图默认加墨：对比度 1.5，禁止写出纯黑。"""

    from PIL import ImageEnhance

    factor = float(contrast)
    if abs(factor - 1.0) > 1e-6:
        gray = ImageEnhance.Contrast(gray).enhance(factor)
    return gray.point(lambda pixel: 1 if pixel <= 0 else pixel)


def save_png(
    fig,
    destination: Path,
    *,
    style: PresenterStyle | None = None,
    flatten_gray: bool = False,
    contrast: float | None = None,
) -> Path:
    presenter = style or PresenterStyle()
    destination.parent.mkdir(parents=True, exist_ok=True)
    dpi = int(round(float(getattr(fig, "dpi", 0) or DEFAULT_SHEET_DPI)))
    fig.savefig(
        destination,
        dpi=dpi,
        bbox_inches=None,
        pad_inches=0,
        facecolor=presenter.paper,
        edgecolor=presenter.paper,
    )
    plt.close(fig)
    if flatten_gray:
        from PIL import Image

        image = Image.open(destination)
        size = image.size
        gray = image.convert("L") if image.mode != "L" else image
        factor = DEFAULT_UNDERLAY_CONTRAST if contrast is None else float(contrast)
        gray = apply_underlay_look(gray, contrast=factor)
        rgb = gray.convert("RGB")
        if rgb.size != size:
            # convert() must not resample; refuse to bilinear up/down.
            raise RuntimeError(f"flatten_gray changed size {size} -> {rgb.size}")
        rgb.save(destination, dpi=(dpi, dpi))
    return destination


def pad_box(
    box: tuple[float, float, float, float],
    *,
    ratio: float = 0.1,
    minimum: float = 900.0,
) -> tuple[float, float, float, float]:
    width = max(box[2] - box[0], 1.0)
    height = max(box[3] - box[1], 1.0)
    dx = max(width * ratio, minimum)
    dy = max(height * ratio, minimum)
    return (box[0] - dx, box[1] - dy, box[2] + dx, box[3] + dy)


def union_boxes(
    boxes: Sequence[tuple[float, float, float, float]],
) -> tuple[float, float, float, float] | None:
    if not boxes:
        return None
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )
