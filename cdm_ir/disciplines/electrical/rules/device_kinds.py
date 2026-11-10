"""电气设备名称 → 语义种类（GB/T 50786 / GB/T 4728 词类，不是某张图的名词表）。

只认名称里的词类后缀：灯、开关、插座、箱/屏、探测器……。
具体回路名、院内型号、块名不进规则。
"""

from __future__ import annotations

from typing import Mapping

KIND_LAMP = "lamp"
KIND_SWITCH = "switch"
KIND_SOCKET = "socket"
KIND_PANEL = "panel"
KIND_DETECTOR = "detector"
KIND_ALARM = "alarm"
KIND_SPEAKER = "speaker"
KIND_BUTTON = "button"
KIND_MODULE = "module"
KIND_ISOLATOR = "isolator"
KIND_DISPLAY = "display"
KIND_FUSE = "fuse"
KIND_BREAKER = "breaker"
KIND_SPD = "spd"
KIND_GROUNDING = "grounding"
KIND_DEVICE = "device"

#: 长后缀优先。扬声器箱先于箱，标志灯先于灯。
_KIND_SUFFIXES: tuple[tuple[str, str], ...] = (
    ("探测器", KIND_DETECTOR),
    ("警报器", KIND_ALARM),
    ("扬声器", KIND_SPEAKER),
    ("插座", KIND_SOCKET),
    ("出线口", KIND_SOCKET),
    ("开关", KIND_SWITCH),
    ("配电箱", KIND_PANEL),
    ("电度表箱", KIND_PANEL),
    ("配电屏", KIND_PANEL),
    ("按钮", KIND_BUTTON),
    ("模块", KIND_MODULE),
    ("隔离器", KIND_ISOLATOR),
    ("显示器", KIND_DISPLAY),
    ("控制器", KIND_DISPLAY),
    ("熔断器", KIND_FUSE),
    ("断路器", KIND_BREAKER),
    ("避雷器", KIND_SPD),
    ("连接板", KIND_GROUNDING),
    ("灯具", KIND_LAMP),
    ("标志灯", KIND_LAMP),
    ("荧光灯", KIND_LAMP),
    ("座灯", KIND_LAMP),
    ("灯", KIND_LAMP),
    ("箱", KIND_PANEL),
    ("屏", KIND_PANEL),
    ("柜", KIND_PANEL),
    ("接地", KIND_GROUNDING),
)


def kind_from_device_name(value: str) -> str | None:
    """设备名称里的词类。图名/说明已在调用方排除。"""

    text = str(value or "").replace(" ", "")
    if not text:
        return None
    for suffix, kind in _KIND_SUFFIXES:
        if suffix in text:
            return kind
    return None


def semantic_kind(identity: Mapping[str, str] | None) -> str:
    """ATTRIB / 图例身份 → L3 candidate_kind。位号是 panel，其余看词类。"""

    if not identity:
        return KIND_DEVICE
    if str(identity.get("kind") or "") == "panel_tag":
        return KIND_PANEL
    return kind_from_device_name(str(identity.get("value") or "")) or KIND_DEVICE
