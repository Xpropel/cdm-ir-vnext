"""PNG 像素框 ↔ 图框归一纸面毫米。像素原点左上，纸面原点左下，Y 翻一次。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .protocol import CLASS_ROLES

PNG_SIG = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True, slots=True)
class YoloBox:
    kind: str
    confidence: float
    bbox_png: tuple[float, float, float, float]
    bbox_sheet_mm: tuple[float, float, float, float]


def png_pixel_size(path: Path) -> tuple[int, int]:
    with Path(path).open("rb") as handle:
        if handle.read(8) != PNG_SIG:
            raise ValueError(f"不是 PNG: {path}")
        length = int.from_bytes(handle.read(4), "big")
        chunk = handle.read(4)
        if chunk != b"IHDR" or length < 8:
            raise ValueError(f"PNG 缺少 IHDR: {path}")
        width = int.from_bytes(handle.read(4), "big")
        height = int.from_bytes(handle.read(4), "big")
    if width <= 0 or height <= 0:
        raise ValueError(f"PNG 尺寸非法: {path} {width}x{height}")
    return width, height


def png_xyxy_to_sheet_mm(
    xyxy: Sequence[float],
    png_size: Sequence[int],
    paper_mm: Sequence[float],
) -> list[float]:
    """PNG 像素 xyxy（左上原点）→ 图框归一纸面毫米 xyxy（左下原点）。"""

    px0, py0, px1, py1 = (float(xyxy[0]), float(xyxy[1]), float(xyxy[2]), float(xyxy[3]))
    width, height = float(png_size[0]), float(png_size[1])
    paper_w, paper_h = float(paper_mm[0]), float(paper_mm[1])
    if width <= 0 or height <= 0 or paper_w <= 0 or paper_h <= 0:
        return [0.0, 0.0, 0.0, 0.0]
    x0 = px0 / width * paper_w
    x1 = px1 / width * paper_w
    y0 = (1.0 - py1 / height) * paper_h
    y1 = (1.0 - py0 / height) * paper_h
    left, right = (x0, x1) if x0 <= x1 else (x1, x0)
    bottom, top = (y0, y1) if y0 <= y1 else (y1, y0)
    left = min(max(left, 0.0), paper_w)
    right = min(max(right, 0.0), paper_w)
    bottom = min(max(bottom, 0.0), paper_h)
    top = min(max(top, 0.0), paper_h)
    return [round(left, 1), round(bottom, 1), round(right, 1), round(top, 1)]


def boxes_from_raw(
    raw_boxes: Sequence[Mapping[str, Any]],
    *,
    png_size: Sequence[int],
    paper_mm: Sequence[float],
) -> list[YoloBox]:
    rows: list[YoloBox] = []
    for item in raw_boxes:
        kind = str(item.get("kind") or "").strip()
        if kind not in CLASS_ROLES:
            continue
        png_box = item.get("bbox_png") or item.get("xyxy")
        if not isinstance(png_box, Sequence) or len(png_box) < 4:
            continue
        pixel = (
            float(png_box[0]),
            float(png_box[1]),
            float(png_box[2]),
            float(png_box[3]),
        )
        sheet = png_xyxy_to_sheet_mm(pixel, png_size, paper_mm)
        if sheet[2] <= sheet[0] or sheet[3] <= sheet[1]:
            continue
        rows.append(
            YoloBox(
                kind=kind,
                confidence=float(item.get("confidence") or item.get("conf") or 0.0),
                bbox_png=pixel,
                bbox_sheet_mm=(sheet[0], sheet[1], sheet[2], sheet[3]),
            )
        )
    return rows
