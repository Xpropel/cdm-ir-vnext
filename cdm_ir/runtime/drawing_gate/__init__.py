"""Packaging-ready YOLO drawing-gate inference client."""

from .client import detect_pngs
from .coord import YoloBox, boxes_from_raw, png_pixel_size, png_xyxy_to_sheet_mm
from .protocol import CLASS_NAMES, CLASS_ROLES
from .resolve import default_conf, default_imgsz, default_weights, default_yolo_python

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
