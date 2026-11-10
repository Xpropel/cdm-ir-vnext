"""Presenter colors and stroke policy.

Base sheet uses ``ink`` for geometry and ``font_color`` for glyphs/title.
``font_color`` defaults to ``ink``. Extractors do not put usage colors here.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from matplotlib import font_manager

INK = "#4a4a4a"
PAPER = "#ffffff"
FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/System/Library/Fonts/PingFang.ttc",
)
LIGHT_FONT_CANDIDATES = (
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
)


@dataclass(frozen=True)
class PresenterStyle:
    """Stable config later extractors pass into the presenter.

    ``ink``
        Geometry (lines, arcs, hatch, fills). Never CAD ACI / ByLayer.
    ``paper``
        Figure, axes, and PNG background. One color; no gray margin.
    ``font_color``
        SHX/TTF glyphs, MTEXT, TEXT, title. ``None`` means same as ``ink``.
    ``hatch_fill_alpha`` / ``point_alpha``
        Same ink, lighter via alpha (gray AA, not a second hue).
    """

    ink: str = INK
    paper: str = PAPER
    font_color: str | None = None
    hatch_fill_alpha: float = 0.22
    point_alpha: float = 0.85
    glyph_stroke_width: float = 0.45  # max SHX stroke in points; draw uses ~0.02 em
    snap: bool = True

    @property
    def resolved_font_color(self) -> str:
        return self.ink if self.font_color is None else self.font_color

    def stroke_width(self, linewt: Any) -> float:
        """CAD linewt → matplotlib width. ByLayer / default stay mid-weight."""

        try:
            value = int(linewt)
        except (TypeError, ValueError):
            return 0.45
        if value in (0, 29, 31):
            return 0.45
        return max(0.35, min(2.4, value / 25.0))

    def artist_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        if self.snap:
            kwargs["snap"] = True
        return kwargs


DEFAULT_STYLE = PresenterStyle()


def chinese_font(size: float, *, light: bool = False):
    path = _cjk_font_path(light=light)
    weight = "light" if light else "normal"
    if path:
        return font_manager.FontProperties(fname=path, size=size, weight=weight)
    return font_manager.FontProperties(size=size, weight=weight)


def _cjk_font_path(*, light: bool = False) -> str | None:
    candidates = LIGHT_FONT_CANDIDATES if light else FONT_CANDIDATES
    for path in candidates:
        if Path(path).is_file():
            return path
    return None


def apply_presenter_rc(style: PresenterStyle) -> None:
    """Grayscale-safe Agg: no LCD hinting, no C0 cycle, paper everywhere."""

    import matplotlib
    from matplotlib import cycler

    matplotlib.rcParams.update(
        {
            "figure.facecolor": style.paper,
            "figure.edgecolor": style.paper,
            "savefig.facecolor": style.paper,
            "savefig.edgecolor": style.paper,
            "axes.facecolor": style.paper,
            "path.snap": True,
            "text.antialiased": True,
            "lines.antialiased": True,
            "patch.antialiased": True,
            "text.hinting": "none",
            "axes.prop_cycle": cycler(color=[style.ink]),
        }
    )
