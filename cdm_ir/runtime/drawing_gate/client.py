"""Drawing-gate inference client: in-process ultralytics, else subprocess worker."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Sequence

from .protocol import make_request, parse_reply
from .resolve import default_conf, default_imgsz, default_weights, default_yolo_python

_WORKER = Path(__file__).with_name("worker.py")


def _predict_inprocess(
    paths: Sequence[Path],
    weights: Path,
    imgsz: int,
    conf: float,
) -> dict[str, list[dict[str, Any]]]:
    from .worker import predict_inprocess

    return predict_inprocess(paths, weights, imgsz, conf)


def _python_for_subprocess(python: Path) -> Path:
    if python.is_symlink() or python.is_file():
        return python.absolute()
    return python.resolve()


def _predict_subprocess(
    paths: Sequence[Path],
    weights: Path,
    imgsz: int,
    conf: float,
    python: Path,
) -> dict[str, list[dict[str, Any]]]:
    if not python.is_file() and not python.is_symlink():
        raise RuntimeError(
            "本机 Python 没有 ultralytics，也找不到 YOLO 解释器："
            f"{python}。请安装 ultralytics，或设置 CDM_IR_YOLO_PYTHON / "
            "CDM_IR_YOLO_CONFIG / .drawing-gate.json。"
        )
    payload = make_request(paths, weights=weights, imgsz=imgsz, conf=conf)
    with tempfile.TemporaryDirectory(prefix="cdm-ir-yolo-") as tmp:
        root = Path(tmp)
        request = root / "request.json"
        reply = root / "reply.json"
        request.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        completed = subprocess.run(
            [str(python), str(_WORKER.resolve()), str(request), str(reply)],
            check=False,
            capture_output=True,
            text=True,
            env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
        )
        if completed.returncode != 0 or not reply.is_file():
            detail = (completed.stderr or completed.stdout or "").strip()
            raise RuntimeError(
                f"YOLO 子进程失败 ({completed.returncode}): {detail or 'no output'}"
            )
        payload_out = json.loads(reply.read_text(encoding="utf-8"))
    return parse_reply(payload_out)


def detect_pngs(
    images: Sequence[Path],
    *,
    weights: Path | None = None,
    imgsz: int | None = None,
    conf: float | None = None,
    yolo_python: Path | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """对多张临摹 PNG 一次推理。返回 {绝对路径: raw boxes}。不改图像对比度。"""

    paths = [Path(item).expanduser().resolve() for item in images if item]
    if not paths:
        return {}
    missing = [str(path) for path in paths if not path.is_file()]
    if missing:
        raise FileNotFoundError("缺少临摹 PNG: " + ", ".join(missing[:8]))
    weight_path = Path(weights or default_weights()).expanduser().resolve()
    if not weight_path.is_file():
        raise FileNotFoundError(
            f"缺少 YOLO 权重: {weight_path}。设置 CDM_IR_YOLO_WEIGHTS，"
            "或 CDM_IR_YOLO_CONFIG / .drawing-gate.json。"
        )
    size = int(imgsz if imgsz is not None else default_imgsz())
    score = float(conf if conf is not None else default_conf())
    try:
        return _predict_inprocess(paths, weight_path, size, score)
    except ImportError:
        python = Path(yolo_python or default_yolo_python()).expanduser()
        python = _python_for_subprocess(python)
        return _predict_subprocess(paths, weight_path, size, score, python)
