"""坐标框架的单一出处：三套坐标系声明与全部合法换算。

项目里只允许三套坐标系，任何模块不得私设第四套或另写换算：

1. **世界毫米（model）**：模型空间坐标，结构几何的原生单位。
   轴距、构件尺寸、CAD-IR 的 bbox 都在这套系里。
2. **纸面毫米（paper）**：图纸空间尺寸。国标符号的判据（轴号泡直径
   8–10mm、图签栏宽）只在这套系里成立。世界 → 纸面除以出图比例。
3. **图框归一（sheet）**：把世界坐标下的图框拉到 [0, paper_w]×[0, paper_h]
   的纸面矩形。图面分区、图签定位在这套系里比较。

出图比例的解析（图签 "1:100" 或 frame_spec 宽度比）也在这里，
provenance 是图签文字，属于纸面语法而非某个提取器的私产。
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

DEFAULT_SHEET_SCALE = 100.0

_SCALE_RE = re.compile(r"1\s*:\s*(\d+(?:\.\d+)?)")


def parse_sheet_scale(context: Mapping[str, Any]) -> float:
    """从 sheet context 解析出图比例（1:N 的 N）。失败回退 1:100。

    ``plot_scale`` 是图框自己按标准幅面量出的世界单位/纸面毫米，与
    ``frame_spec`` 的宽度比是同一个量，只是图框已经算好了。没有比例文字、
    也没有 frame_spec 的几何图框只剩这一个真实来源：少了它就落到 1:100，
    而这批图的世界坐标本就是纸面毫米，轴号圈半径会被算小一百倍。
    """

    raw = str(context.get("scale") or "")
    match = _SCALE_RE.fullmatch(raw)
    if match:
        value = float(match.group(1))
        if value > 0:
            return value
    measured = _frame_measured_scale(context)
    if measured is not None:
        return measured
    return DEFAULT_SHEET_SCALE


def _frame_measured_scale(context: Mapping[str, Any]) -> float | None:
    """图框量出的世界单位/纸面毫米，没量出来则 None。"""

    try:
        plotted = float(context.get("plot_scale") or 0.0)
    except (TypeError, ValueError):
        plotted = 0.0
    if plotted > 0:
        return plotted
    spec = (
        context.get("frame_spec")
        if isinstance(context.get("frame_spec"), Mapping)
        else {}
    )
    width = spec.get("width") if isinstance(spec, Mapping) else None
    scaled = spec.get("scaled_width") if isinstance(spec, Mapping) else None
    try:
        if width and scaled and float(width) > 0:
            return float(scaled) / float(width)
    except (TypeError, ValueError):
        pass
    return None


def world_to_paper(length_mm: float, scale: float) -> float:
    """世界毫米 → 纸面毫米。scale 非法时返回 0（判据自然不命中）。"""

    if scale <= 0:
        return 0.0
    return float(length_mm) / float(scale)


def paper_diameter_mm(radius_model_mm: float, scale: float) -> float:
    """世界坐标半径 → 纸面直径。轴号泡/钢筋圈判径的唯一换算。"""

    return 2.0 * world_to_paper(radius_model_mm, scale)


def world_box_to_sheet(
    box: Sequence[float], frame: Sequence[float], paper: Sequence[float]
) -> tuple[float, float, float, float]:
    """世界 bbox → 图框归一纸面 bbox。

    frame 是该页图框的世界 bbox，paper 是 (paper_w, paper_h)。
    图框退化（零宽/零高）时返回零矩形，调用方按空处理。
    """

    fx0, fy0, fx1, fy1 = frame
    sx, sy = paper
    span_x = fx1 - fx0
    span_y = fy1 - fy0
    if abs(span_x) <= 1e-9 or abs(span_y) <= 1e-9:
        return (0.0, 0.0, 0.0, 0.0)
    return (
        (box[0] - fx0) / span_x * sx,
        (box[1] - fy0) / span_y * sy,
        (box[2] - fx0) / span_x * sx,
        (box[3] - fy0) / span_y * sy,
    )


def sheet_box_to_world(
    box: Sequence[float], frame: Sequence[float], paper: Sequence[float]
) -> tuple[float, float, float, float]:
    """图框归一纸面 bbox → 世界 bbox。``world_box_to_sheet`` 的逆。

    纸面宽高退化时返回零矩形，调用方按空处理。
    """

    fx0, fy0, fx1, fy1 = frame
    sx, sy = paper
    span_x = fx1 - fx0
    span_y = fy1 - fy0
    if abs(sx) <= 1e-9 or abs(sy) <= 1e-9:
        return (0.0, 0.0, 0.0, 0.0)
    return (
        fx0 + box[0] / sx * span_x,
        fy0 + box[1] / sy * span_y,
        fx0 + box[2] / sx * span_x,
        fy0 + box[3] / sy * span_y,
    )
