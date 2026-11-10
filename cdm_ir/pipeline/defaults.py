"""Shared schema version and env-driven input paths. No machine-local defaults."""

from __future__ import annotations

import os
from pathlib import Path


SCHEMA_VERSION = "0.3.0"
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def env_path(name: str) -> Path | None:
    value = os.environ.get(name)
    return Path(value).expanduser() if value else None


def require_env_path(name: str) -> Path:
    path = env_path(name)
    if path is None:
        raise FileNotFoundError(
            f"未设置 {name}。通用编译器没有内置样例图纸路径，请 export {name}=<path>"
        )
    return path


DEFAULT_DWG_PATH = env_path("CDM_IR_DWG_PATH")
DEFAULT_LIBREDWG_ROOT = env_path("CDM_IR_LIBREDWG_ROOT")
DEFAULT_LIBREDWG_CAD_IR_ROOT = env_path("CDM_IR_CAD_IR_ROOT")
DEFAULT_OBJECTARX_ROOT = env_path("CDM_IR_OBJECTARX_ROOT")
DEFAULT_OUTPUT_ROOT = env_path("CDM_IR_OUTPUT_ROOT")
