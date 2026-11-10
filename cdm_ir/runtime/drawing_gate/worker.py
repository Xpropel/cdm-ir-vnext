"""CLI worker: the only module allowed to import ultralytics, and only at predict time."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from .protocol import CLASS_ROLES


def results_to_raw(results: Any, names: Mapping[Any, Any] | None) -> dict[str, list[dict[str, Any]]]:
    mapping = {int(key): str(value) for key, value in dict(names or {}).items()}
    out: dict[str, list[dict[str, Any]]] = {}
    for result in results or ():
        path = str(Path(getattr(result, "path", "") or "").resolve())
        rows: list[dict[str, Any]] = []
        boxes = getattr(result, "boxes", None)
        if boxes is None:
            out[path] = rows
            continue
        xyxy = boxes.xyxy.tolist() if getattr(boxes, "xyxy", None) is not None else []
        cls_ids = boxes.cls.tolist() if getattr(boxes, "cls", None) is not None else []
        confs = boxes.conf.tolist() if getattr(boxes, "conf", None) is not None else []
        for index, pixel in enumerate(xyxy):
            class_id = int(cls_ids[index]) if index < len(cls_ids) else -1
            kind = mapping.get(class_id, "")
            if kind not in CLASS_ROLES:
                continue
            rows.append(
                {
                    "kind": kind,
                    "confidence": float(confs[index]) if index < len(confs) else 0.0,
                    "bbox_png": [float(pixel[0]), float(pixel[1]), float(pixel[2]), float(pixel[3])],
                }
            )
        out[path] = rows
    return out


def predict_inprocess(
    paths: Sequence[Path],
    weights: Path,
    imgsz: int,
    conf: float,
) -> dict[str, list[dict[str, Any]]]:
    from ultralytics import YOLO

    model = YOLO(str(weights))
    results = model.predict(
        source=[str(path) for path in paths],
        imgsz=imgsz,
        conf=conf,
        verbose=False,
        save=False,
        stream=False,
    )
    return results_to_raw(results, model.names)


def cli(argv: Sequence[str]) -> int:
    if len(argv) != 3:
        print("usage: worker.py REQUEST.json REPLY.json", file=sys.stderr)
        return 2
    request = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    images = [Path(item) for item in request.get("images") or []]
    payload = predict_inprocess(
        images,
        Path(str(request["weights"])),
        int(request["imgsz"]),
        float(request["conf"]),
    )
    Path(argv[2]).write_text(
        json.dumps({"images": payload}, ensure_ascii=False),
        encoding="utf-8",
    )
    return 0


def main() -> int:
    return cli(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
