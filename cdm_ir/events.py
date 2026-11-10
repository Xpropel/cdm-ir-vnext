"""进程内实时事件总线：给网页查看器直播管线进度用。

设计约束：
- 默认关闭。只有设置了环境变量 ``CDM_IR_LIVE_EVENTS``（指向一个
  NDJSON 文件路径）时才落盘，管线其余行为不受影响。
- 追加写、每行一个 JSON 事件，页面端轮询增量读取即可实现直播；
  与回放页的 events.json 共用同一事件语义（kind + payload）。
- 线程安全（管线里 LLM 调用是多线程并发的）。
- 绝不抛异常：直播是旁路能力，任何 IO 失败都不能影响构建本身。
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

ENVIRONMENT_VARIABLE = "CDM_IR_LIVE_EVENTS"

_write_lock = threading.Lock()
_sequence_lock = threading.Lock()
_sequence = 0


def live_events_path() -> Path | None:
    """当前直播事件文件路径；未开启直播时返回 None。"""

    raw = os.environ.get(ENVIRONMENT_VARIABLE, "").strip()
    return Path(raw) if raw else None


def emit(kind: str, **payload: Any) -> None:
    """追加一条直播事件；未开启直播时是纯 no-op。"""

    path = live_events_path()
    if path is None:
        return
    global _sequence
    with _sequence_lock:
        _sequence += 1
        sequence = _sequence
    event = {
        "seq": sequence,
        "ts": round(time.time(), 3),
        "kind": kind,
        **payload,
    }
    try:
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        path.parent.mkdir(parents=True, exist_ok=True)
        with _write_lock:
            with path.open("a", encoding="utf-8") as stream:
                stream.write(line)
                stream.write("\n")
    except (OSError, TypeError, ValueError):
        pass
