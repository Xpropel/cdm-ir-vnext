"""YOLO 图面闸门：临摹 PNG → 类别框。框只钉位置，不赋构件身份。

实现在 cdm_ir.runtime.drawing_gate；本模块保持原 import 路径。
"""

from __future__ import annotations

from cdm_ir.runtime.drawing_gate import (
    CLASS_NAMES,
    CLASS_ROLES,
    YoloBox,
    boxes_from_raw,
    default_conf,
    default_imgsz,
    default_weights,
    default_yolo_python,
    detect_pngs,
    png_pixel_size,
    png_xyxy_to_sheet_mm,
)

__all__ = (
    "CLASS_NAMES",
    "CLASS_ROLES",
    "YoloBox",
    "boxes_from_raw",
    "default_conf",
    "default_imgsz",
    "default_weights",
    "default_yolo_python",
    "detect_pngs",
    "png_pixel_size",
    "png_xyxy_to_sheet_mm",
)

if __name__ == "__main__":
    from cdm_ir.runtime.drawing_gate.worker import main

    raise SystemExit(main())
