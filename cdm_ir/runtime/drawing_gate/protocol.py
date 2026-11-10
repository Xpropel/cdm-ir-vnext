"""Drawing-gate class names and request/reply JSON. No detector imports."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

CLASS_NAMES = ("主体", "表格", "说明", "图签", "详图")
CLASS_ROLES = {
    "主体": "main",
    "表格": "table",
    "说明": "note",
    "图签": "title_block",
    "详图": "detail",
}


def make_request(
    images: Sequence[Path | str],
    *,
    weights: Path | str,
    imgsz: int,
    conf: float,
) -> dict[str, Any]:
    return {
        "images": [str(item) for item in images],
        "weights": str(weights),
        "imgsz": int(imgsz),
        "conf": float(conf),
    }


def parse_reply(payload: Any) -> dict[str, list[dict[str, Any]]]:
    if not isinstance(payload, Mapping):
        raise RuntimeError("YOLO 子进程返回不是对象")
    boxes = payload.get("images") or {}
    if not isinstance(boxes, Mapping):
        raise RuntimeError("YOLO 子进程返回不是对象")
    return {str(key): list(value) for key, value in boxes.items()}
