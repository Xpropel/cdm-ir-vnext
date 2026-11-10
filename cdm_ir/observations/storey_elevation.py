"""层高/标高两侧入证（命名规则，不裁决）。

国标图面语法只钉「有出处的数字」。建施说明与结施层高表是两套证据。
禁止取平均、禁止取一侧当真值。冲突只报 discrepancy。
"""

RULE_ID = "storey_elevation_sides"
FORBIDDEN = (
    "average_height",
    "pick_one_side",
    "notes_override_table",
    "table_override_notes",
)
