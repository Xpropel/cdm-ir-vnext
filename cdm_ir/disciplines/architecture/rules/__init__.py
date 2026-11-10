"""建筑专业已落地的代码规则。提取器实现经本包再导出，避免与 extractors 循环导入。"""

from importlib import import_module

from .index_bubble import RULE_ID as INDEX_BUBBLE
from .index_bubble import identify_index_bubbles, text_sits_in_bubble

AREA_NOTE = "area_note"
DOOR_WINDOW_MARK = "door_window_mark"
OPENING_SYMBOL = "opening_symbol"
SCHEDULE_ROW = "schedule_row"
WALL_LEAF = "wall_leaf"

CODE_RULE_IDS = (DOOR_WINDOW_MARK, WALL_LEAF)
DRAWING_RULE_IDS = (OPENING_SYMBOL, AREA_NOTE, INDEX_BUBBLE, SCHEDULE_ROW)

_LAZY_ATTRS = {
    "DoorWindowIdentity": "cdm_ir.disciplines.architecture.extractors.door",
    "WallLeaf": "cdm_ir.disciplines.architecture.extractors.wall_leaf",
    "compose_fire_marks": "cdm_ir.disciplines.architecture.extractors.door",
    "identify_area_notes": "cdm_ir.disciplines.architecture.extractors.area_note",
    "identify_door_windows": "cdm_ir.disciplines.architecture.extractors.door",
    "identify_opening_symbols": "cdm_ir.disciplines.architecture.extractors.opening_symbol",
    "identify_schedule_rows": "cdm_ir.disciplines.architecture.extractors.door_window_schedule",
    "identify_wall_leaves": "cdm_ir.disciplines.architecture.extractors.wall_leaf",
    "is_area_note": "cdm_ir.disciplines.architecture.extractors.area_note",
    "is_schedule_mark": "cdm_ir.disciplines.architecture.extractors.door_window_schedule",
    "is_type_mark": "cdm_ir.disciplines.architecture.extractors.door",
    "mark_inside_index_bubble": "cdm_ir.disciplines.architecture.extractors.door",
}

__all__ = [
    "AREA_NOTE",
    "CODE_RULE_IDS",
    "DRAWING_RULE_IDS",
    "DOOR_WINDOW_MARK",
    "DoorWindowIdentity",
    "INDEX_BUBBLE",
    "OPENING_SYMBOL",
    "SCHEDULE_ROW",
    "WALL_LEAF",
    "WallLeaf",
    "compose_fire_marks",
    "identify_area_notes",
    "identify_door_windows",
    "identify_index_bubbles",
    "identify_opening_symbols",
    "identify_schedule_rows",
    "identify_wall_leaves",
    "is_area_note",
    "is_schedule_mark",
    "is_type_mark",
    "mark_inside_index_bubble",
    "text_sits_in_bubble",
]


def __getattr__(name: str):
    module_name = _LAZY_ATTRS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(module_name), name)
