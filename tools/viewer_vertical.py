"""查看器竖向取数：只读 ``vertical_system``，禁止图名猜层。

实现在 ``cdm_ir.vertical.view``。本文件保持 7-1 导入路径。
已废止：用图名 token（「一层」「二层」「屋面」）去层高表抄 z。
"""

from cdm_ir.vertical.view import (
    VERTICAL_REL,
    Z_DERIVED,
    Z_EVIDENCED,
    Z_STATUSES,
    Z_UNRESOLVED,
    MemberZ,
    SheetZ,
    VerticalSystemView,
    resolve_sheet_z,
)

__all__ = [
    "VERTICAL_REL",
    "Z_DERIVED",
    "Z_EVIDENCED",
    "Z_STATUSES",
    "Z_UNRESOLVED",
    "MemberZ",
    "SheetZ",
    "VerticalSystemView",
    "resolve_sheet_z",
]
