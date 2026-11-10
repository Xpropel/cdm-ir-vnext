"""窗号入座提取器。

与门共用 ``identify_door_windows``；注册表分两个 id，避免后期方言分叉再拆一次。

身份：类型编号 + 墙厚带扇线 + 规定注写位。无编号不成窗。
窗台/洞口高只消费 ``opening_height`` 的轴立面 Path A；本文件不调用
``collect_axis_elevation_sills``，不写 ``sill_mm``。高度器不进 ``depends_on``。
"""

from __future__ import annotations

from cdm_ir.disciplines.architecture.extractors.door import (
    CONSUMED_BINDING_STATUSES,
    DoorWindowIdentity,
    RULE_ID,
    compose_fire_marks,
    emit_mark_to_member_edges,
    identify_door_windows,
    is_seating_door_window_mark,
    is_type_mark,
    mark_in_prescribed_seat,
    mark_inside_index_bubble,
    opening_kind,
    write_native_mark_to_member_edges,
)

MANIFEST = {
    "id": "window_extractor",
    "title": "窗号入座",
    "discipline": "architecture",
    "grammar_layer": "discipline_notation",
    "depends_on": (
        "annotation_extractor",
        "index_bubble",
        "opening_symbol_extractor",
    ),
    "consumes": (
        "annotation_extractor",
        "index_bubble",
        "opening_symbol_extractor",
    ),
    "emits": ("window",),
    "code_paths": (
        "cdm_ir.disciplines.architecture.extractors.window",
        "cdm_ir.disciplines.architecture.extractors.door",
    ),
    "overlay": "candidates",
    "in_default_pipeline": True,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "identify_door_windows",
    "consumes_edge_types": ("mark_to_member",),
    "consumes_status_literals": CONSUMED_BINDING_STATUSES,
}

__all__ = [
    "DoorWindowIdentity",
    "MANIFEST",
    "RULE_ID",
    "compose_fire_marks",
    "emit_mark_to_member_edges",
    "identify_door_windows",
    "is_seating_door_window_mark",
    "is_type_mark",
    "mark_in_prescribed_seat",
    "mark_inside_index_bubble",
    "opening_kind",
    "write_native_mark_to_member_edges",
]
