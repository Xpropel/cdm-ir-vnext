"""通道分流：图种闭集 → 几何通道 / 阅读通道（唯一映射表）。

每页 SheetContext 在 L2 落两个布尔：

- ``geometry_channel``：平面 / 详图 / 剖面 / 立面类图种，轴线、文字标注、
  尺寸、区域提取器处理；
- ``reading_channel``：总说明、系统图（配电系统图＝回路表、给水系统图＝
  立管拓扑，是机电的信息主粮）、材料表、目录，走 LLM 表格 / 条款通道。

两者可以同时为 True（例如带表格的平面图，将来图种细分后由本表表达）。
决策依据只有 view_type / sheet_category 两个闭集字段；禁止图名子串、
项目名、院名特判。下游（cdm_ir/spatial/extractor_io.notes_skip_reason 等）
只消费落进 SheetContext 的字段，不得另抄一份映射。
"""

from __future__ import annotations

import re

# 几何通道图种闭集：图形语义靠几何提取器（GB/T 50001 的平面 / 立面 /
# 剖面 / 详图形式，含各专业平面图种；schematic_view 示意图仍是平面形式）。
GEOMETRY_VIEW_TYPES = frozenset(
    {
        # 结构 / 建筑
        "architecture_plan",
        "structural_plan",
        "column_plan",
        "beam_plan",
        "slab_plan",
        "pile_plan",
        "pile_cap_plan",
        "wall_plan",
        "wall_section",
        "elevation",
        "section",
        # 电气（GB/T 50786）
        "lighting_plan",
        "power_plan",
        "weak_current_plan",
        "lightning_plan",
        "grounding_plan",
        # 暖通（GB/T 50114）
        "duct_plan",
        # 给排水 / 消防（GB/T 50106）
        "water_plan",
        "drainage_plan",
        "water_drainage_plan",
        "sprinkler_plan",
        "fire_hydrant_plan",
        # 示意图（平面形式的示意性图样）与未识别图种：宁可空跑，不静默丢页。
        "schematic_view",
        "drawing_view",
    }
)

# 阅读通道图种闭集：信息在文字 / 表格 / 拓扑注记里，几何提取器无粮可吃。
READING_VIEW_TYPES = frozenset(
    {
        "general_notes",
        "schedule_or_list",
        "drawing_directory",
        "system_diagram",
    }
)

READING_CATEGORIES = frozenset(
    {
        "general_notes",
        "schedule",
        "notes_and_directory",
        "system_diagram",
    }
)


# 图名里的「见……」是跨页索引，不是本页图种。
_SEE_PAREN_RE = re.compile(r"[（(][^）)]*见[^）)]*[）)]")
_SEE_TAIL_RE = re.compile(r"见[^，。；;\s]+")

# 这些图种的图名即使出现「梁/板/柱」也不开构件通道。
# 示意图含「板」不是板平法；说明/表/系统图不是施工平面。
_VIEW_CHANNELS_FIXED = frozenset(
    {
        "general_notes",
        "schedule_or_list",
        "drawing_directory",
        "system_diagram",
        "schematic_view",
        "elevation",
        "section",
        "wall_section",
    }
)

_TITLE_MEMBER_CHANNELS = (
    ("柱", "column_plan"),
    ("梁", "beam_plan"),
    ("板", "slab_plan"),
)

# 柱墙定位 / 墙柱定位：主类型仍是柱，通道加墙平面。
# 禁止用光秃的「墙」当开关，「剪力墙边缘构件」也会中招。
_WALL_PLAN_CHANNEL_TITLES = ("柱墙定位", "墙柱定位")


def title_primary_for_view(title: str) -> str:
    """去掉「见××」索引后的图名主体，供图种与通道判定共用。"""

    primary = _SEE_PAREN_RE.sub("", str(title or ""))
    return _SEE_TAIL_RE.sub("", primary)


def resolve_view_channels(title: str, view_type: str) -> tuple[str, ...]:
    """图名点名的平法图种都开通道。主 view_type 仍保留。

    「一层梁、板、柱施工图」主类型仍是 beam_plan，但板/柱通道一并打开。
    「一层柱平面图（梁配筋见结施-05）」里的梁已被 title_primary 剥掉，
    只开柱通道。编号前缀、图层名不参与判定。
    """

    view = str(view_type or "")
    if view in _VIEW_CHANNELS_FIXED:
        return (view,) if view else ()
    primary = title_primary_for_view(title)
    named: list[str] = []
    for token, channel in _TITLE_MEMBER_CHANNELS:
        if token not in primary:
            continue
        if channel == "slab_plan" and "示意图" in primary:
            continue
        named.append(channel)
    if any(token in primary for token in _WALL_PLAN_CHANNEL_TITLES):
        named.append("wall_plan")
    channels: list[str] = []
    if view:
        channels.append(view)
    for channel in named:
        if channel not in channels:
            channels.append(channel)
    return tuple(channels)


def view_channels_from_context(context: object) -> frozenset[str]:
    """读 SheetContext 已落的通道；旧产物缺字段时按图名补算。"""

    record = context if isinstance(context, dict) else {}
    stored = record.get("view_channels") if isinstance(record, dict) else None
    if isinstance(stored, (list, tuple)) and stored:
        return frozenset(str(item) for item in stored if item)
    title = ""
    view_type = ""
    if isinstance(record, dict):
        title = str(
            record.get("original_title")
            or record.get("normalized_title")
            or record.get("title")
            or ""
        )
        view_type = str(record.get("view_type") or "")
    return frozenset(resolve_view_channels(title, view_type))


def resolve_channels(view_type: str, sheet_category: str) -> tuple[bool, bool]:
    """(geometry_channel, reading_channel)，只看两个闭集字段。

    不在任何闭集里的图种归几何通道兜底——与历史跳页行为一致
    （只有说明 / 清单 / 目录类明确不跑几何），保证没有静默丢页。
    """

    view = str(view_type or "")
    category = str(sheet_category or "")
    reading = view in READING_VIEW_TYPES or category in READING_CATEGORIES
    geometry = view in GEOMETRY_VIEW_TYPES or not reading
    return geometry, reading


__all__ = [
    "GEOMETRY_VIEW_TYPES",
    "READING_CATEGORIES",
    "READING_VIEW_TYPES",
    "resolve_channels",
    "resolve_view_channels",
    "title_primary_for_view",
    "view_channels_from_context",
]
