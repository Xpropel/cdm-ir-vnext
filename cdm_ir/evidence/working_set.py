"""正文工作集：先减法，再解析。

图签栏（院标、图框、跨页公司名/签名）交给图签阶梯，可走 LLM，
不进构件通道。``*A`` / ``*D`` / POINT / 3D / BLOCK 定界符不是平面构件。
页上已放置的 ``*U`` 仍可能是墙门线，留在正文。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cdm_ir.dialects import get_dialect_pack
from cdm_ir.evidence.dispositions import SCAFFOLD_DXF


def is_title_owner(owner: str) -> bool:
    return str(owner or "") in get_dialect_pack().title_owners


def is_star_a_owner(owner: str) -> bool:
    name = str(owner or "")
    return name == "*A" or name.startswith("*A")


def is_star_d_owner(owner: str) -> bool:
    name = str(owner or "")
    return name == "*D" or name.startswith("*D")


def is_scaffold_dxf(dxf: str) -> bool:
    return str(dxf or "") in SCAFFOLD_DXF


def skip_stroke_owner(owner: str) -> bool:
    """图签 / 字模 / 尺寸显示块的笔画不成图面画法。页上 *U 仍可成线。"""

    return is_title_owner(owner) or is_star_a_owner(owner) or is_star_d_owner(owner)


def exclusion_class(
    entity: Mapping[str, Any] | None = None,
    *,
    owner_block: str = "",
    dxf: str = "",
) -> str | None:
    """结构性剔除。不看引用：图签与脚手架先出工作集。"""

    owner = str(owner_block or "")
    kind = str(dxf or (entity or {}).get("dxf") or "")
    if is_title_owner(owner):
        return "title"
    if is_star_a_owner(owner):
        return "star_a"
    if is_star_d_owner(owner):
        return "star_d"
    if is_scaffold_dxf(kind):
        return "scaffold_dxf"
    return None


def body_counts(dispositions: Mapping[str, int]) -> dict[str, int]:
    """覆盖率减法：正文 = consumed + sorted_only + unknown。"""

    consumed = int(dispositions.get("consumed") or 0)
    sorted_only = int(dispositions.get("sorted_only") or 0)
    unknown = int(dispositions.get("unknown") or 0)
    decorative = int(dispositions.get("decorative") or 0)
    scaffold = int(dispositions.get("scaffold") or 0)
    body = consumed + sorted_only + unknown
    excluded = decorative + scaffold
    return {
        "consumed": consumed,
        "sorted_only": sorted_only,
        "unknown": unknown,
        "decorative": decorative,
        "scaffold": scaffold,
        "body": body,
        "excluded": excluded,
        "raw": body + excluded,
    }
