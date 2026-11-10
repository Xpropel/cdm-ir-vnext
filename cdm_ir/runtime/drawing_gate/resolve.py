"""Locate drawing-gate weights and interpreter. No machine-local Python defaults."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

_SCHEME_PATH = Path(__file__).with_name("scheme.json")
_ENV_WEIGHTS = "CDM_IR_YOLO_WEIGHTS"
_ENV_PYTHON = "CDM_IR_YOLO_PYTHON"
_ENV_IMGSZ = "CDM_IR_YOLO_IMGSZ"
_ENV_CONF = "CDM_IR_YOLO_CONF"
_ENV_CONFIG = "CDM_IR_YOLO_CONFIG"


def compiler_root() -> Path:
    return Path(__file__).resolve().parents[3]


def config_search_paths() -> list[Path]:
    rows: list[Path] = []
    raw = os.environ.get(_ENV_CONFIG, "").strip()
    if raw:
        rows.append(Path(raw).expanduser())
    rows.append(compiler_root() / ".drawing-gate.json")
    rows.append(Path.home() / ".config/cdm-ir/drawing-gate.json")
    return rows


def _scheme_defaults() -> tuple[int, float]:
    try:
        data = json.loads(_SCHEME_PATH.read_text(encoding="utf-8"))
    except OSError:
        return 1260, 0.8
    if not isinstance(data, Mapping):
        return 1260, 0.8
    imgsz = int(data["imgsz"]) if data.get("imgsz") is not None else 1260
    conf = float(data["conf"]) if data.get("conf") is not None else 0.8
    return imgsz, conf


def _first_config() -> dict[str, Any]:
    env_config = os.environ.get(_ENV_CONFIG, "").strip()
    if env_config:
        path = Path(env_config).expanduser()
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            return dict(data) if isinstance(data, Mapping) else {}
        return {}
    for path in (compiler_root() / ".drawing-gate.json", Path.home() / ".config/cdm-ir/drawing-gate.json"):
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            return dict(data) if isinstance(data, Mapping) else {}
    return {}


def _env_or_config(env_key: str, json_key: str) -> str:
    raw = os.environ.get(env_key, "").strip()
    if raw:
        return raw
    value = _first_config().get(json_key)
    if value is None:
        return ""
    text = str(value).strip()
    return text


def _missing_message(what: str, env_key: str) -> str:
    paths = ", ".join(str(path) for path in config_search_paths())
    return (
        f"缺少 drawing-gate {what}。设置 {env_key}，或 {_ENV_CONFIG}，"
        f"或写入配置文件（搜索顺序: {paths}）。"
    )


def default_imgsz() -> int:
    raw = _env_or_config(_ENV_IMGSZ, "imgsz")
    if raw:
        return int(raw)
    return _scheme_defaults()[0]


def default_conf() -> float:
    raw = _env_or_config(_ENV_CONF, "conf")
    if raw:
        return float(raw)
    return _scheme_defaults()[1]


def default_weights() -> Path:
    raw = _env_or_config(_ENV_WEIGHTS, "weights")
    if not raw:
        raise FileNotFoundError(_missing_message("weights", _ENV_WEIGHTS))
    return Path(raw).expanduser()


def default_yolo_python() -> Path:
    raw = _env_or_config(_ENV_PYTHON, "python")
    if not raw:
        raise RuntimeError(_missing_message("python", _ENV_PYTHON))
    return Path(raw).expanduser()
