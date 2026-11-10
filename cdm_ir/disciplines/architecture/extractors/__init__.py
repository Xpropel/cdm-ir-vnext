"""建筑专业身份提取器。wave-3 再登记到管线；本包只提供实现与 MANIFEST。"""

from importlib import import_module

_LAZY_ATTRS = {
    "AREA_NOTE_MANIFEST": (".area_note", "MANIFEST"),
    "DOOR_MANIFEST": (".door", "MANIFEST"),
    "DOOR_WINDOW_SCHEDULE_MANIFEST": (".door_window_schedule", "MANIFEST"),
    "DoorWindowIdentity": (".door", "DoorWindowIdentity"),
    "OPENING_SYMBOL_MANIFEST": (".opening_symbol", "MANIFEST"),
    "WALL_LEAF_MANIFEST": (".wall_leaf", "MANIFEST"),
    "WINDOW_MANIFEST": (".window", "MANIFEST"),
    "WallLeaf": (".wall_leaf", "WallLeaf"),
    "compose_fire_marks": (".door", "compose_fire_marks"),
    "identify_area_notes": (".area_note", "identify_area_notes"),
    "identify_door_windows": (".door", "identify_door_windows"),
    "identify_opening_symbols": (".opening_symbol", "identify_opening_symbols"),
    "identify_schedule_rows": (".door_window_schedule", "identify_schedule_rows"),
    "identify_schedule_text_rows": (".door_window_schedule", "identify_schedule_text_rows"),
    "identify_wall_leaves": (".wall_leaf", "identify_wall_leaves"),
    "is_area_note": (".area_note", "is_area_note"),
    "is_schedule_mark": (".door_window_schedule", "is_schedule_mark"),
    "is_seating_door_window_mark": (".door", "is_seating_door_window_mark"),
    "is_type_mark": (".door", "is_type_mark"),
    "mark_in_prescribed_seat": (".door", "mark_in_prescribed_seat"),
    "mark_inside_index_bubble": (".door", "mark_inside_index_bubble"),
    "resolve_wall_leaves": (".wall_leaf_resolver", "resolve_wall_leaves"),
}

__all__ = [
    "AREA_NOTE_MANIFEST",
    "DOOR_MANIFEST",
    "DOOR_WINDOW_SCHEDULE_MANIFEST",
    "DoorWindowIdentity",
    "EXTRACTOR_MANIFESTS",
    "OPENING_SYMBOL_MANIFEST",
    "WALL_LEAF_MANIFEST",
    "WINDOW_MANIFEST",
    "WallLeaf",
    "compose_fire_marks",
    "identify_area_notes",
    "identify_door_windows",
    "identify_opening_symbols",
    "identify_schedule_rows",
    "identify_schedule_text_rows",
    "identify_wall_leaves",
    "is_area_note",
    "is_schedule_mark",
    "is_seating_door_window_mark",
    "is_type_mark",
    "mark_in_prescribed_seat",
    "mark_inside_index_bubble",
    "resolve_wall_leaves",
]


def __getattr__(name: str):
    if name == "EXTRACTOR_MANIFESTS":
        return (
            __getattr__("WALL_LEAF_MANIFEST"),
            __getattr__("DOOR_MANIFEST"),
            __getattr__("WINDOW_MANIFEST"),
            __getattr__("OPENING_SYMBOL_MANIFEST"),
            __getattr__("AREA_NOTE_MANIFEST"),
            __getattr__("DOOR_WINDOW_SCHEDULE_MANIFEST"),
        )
    spec = _LAZY_ATTRS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr = spec
    return getattr(import_module(module_name, __name__), attr)
