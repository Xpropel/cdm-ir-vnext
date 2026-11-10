"""P3 判死通道：decorative / scaffold。

裁决不是删除。规则只看块使用拓扑与 DXF 几何类，不把图层名当门槛。
``cited_semantic`` 时构件通道让路；院标 / 图签框是页边家具，
即使被误引用也保持 decorative，不当正文。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cdm_ir.dialects import DEFAULT_DIALECT, get_dialect_pack
from cdm_ir.evidence.coverage import DISPOSITION_RULES

# 缺省空包快照；裁决读 get_dialect_pack()，不是这份冻结别名。
LOGO_BLOCK_NAMES = DEFAULT_DIALECT.logo_block_names
# 3D 面/体/顶点与定界符：显示原语，不是平面构件。
SCAFFOLD_DXF = frozenset(
    {
        "POINT",
        "SEQEND",
        "BLOCK",
        "ENDBLK",
        "SOLID",
        "3DFACE",
        "3DSOLID",
        "BODY",
        "REGION",
        "WIPEOUT",
        "VERTEX_2D",
        "VERTEX_MESH",
        "VERTEX_PFACE",
        "VERTEX_PFACE_FACE",
        "POLYLINE_MESH",
        "POLYLINE_PFACE",
    }
)
TITLE_FRAME_BLOCKS = DEFAULT_DIALECT.title_frame_blocks
# 包装整页的块定义：子实体远多于功能符号。尺度门槛，不看块名。
SHEET_PACKAGING_MIN_CHILDREN = 80
# 纯笔画字块：子实体几乎全是线/弧/填，几乎无属性字。
STROKE_GLYPH_MIN_CHILDREN = 80
STROKE_GLYPH_MIN_RATIO = 0.90
STROKE_GLYPH_MAX_TEXT = 2


def is_space_owner(name: str) -> bool:
    """模型/图纸空间不是块定义，不能按「未 INSERT」判死。"""

    text = str(name or "").upper()
    return text in {"*MODEL_SPACE", "*PAPER_SPACE"} or text.startswith(
        "*PAPER_SPACE"
    ) or text.startswith("*MODEL_SPACE")


def _int_field(entity: Mapping[str, Any], key: str) -> int | None:
    if key not in entity:
        return None
    try:
        return int(entity.get(key) or 0)
    except (TypeError, ValueError):
        return None


def logo_block_entities(
    entity: Mapping[str, Any],
    *,
    cited_semantic: bool,
    cited_sorted: bool,
    owner_block: str,
) -> tuple[str, str] | None:
    """院标块内实体，以及引用它们的 INSERT。块名来自方言包。"""

    del cited_sorted, cited_semantic
    logos = get_dialect_pack().logo_block_names
    if owner_block in logos:
        return "decorative", f"logo_block:{owner_block}"
    name = str(entity.get("definition_name") or "")
    if str(entity.get("dxf") or "") == "INSERT" and name in logos:
        return "decorative", f"logo_insert:{name}"
    return None


def anonymous_star_u(
    entity: Mapping[str, Any],
    *,
    cited_semantic: bool,
    cited_sorted: bool,
    owner_block: str,
) -> tuple[str, str] | None:
    """``*U`` / ``*A`` 系统匿名块内笔画。

    ``*A`` 是字模/形定义：零 INSERT、零 occurrence，不是平面构件。
    前缀是 AutoCAD 匿名语法，不是院内块名。
    """

    del entity, cited_sorted
    if cited_semantic:
        return None
    name = str(owner_block or "")
    if name == "*U" or name.startswith("*U") or name == "*A" or name.startswith("*A"):
        return "scaffold", f"anonymous_block:{name}"
    return None


def scaffold_dxf_entities(
    entity: Mapping[str, Any],
    *,
    cited_semantic: bool,
    cited_sorted: bool,
    owner_block: str,
) -> tuple[str, str] | None:
    """POINT / SEQEND / BLOCK / ENDBLK / 3DFACE 等：辅助点、定界符与 3D 显示面。"""

    del cited_sorted, owner_block
    if cited_semantic:
        return None
    dxf = str(entity.get("dxf") or "")
    if dxf in SCAFFOLD_DXF:
        return "scaffold", f"dxf:{dxf}"
    return None


def free_archtick_insert(
    entity: Mapping[str, Any],
    *,
    cited_semantic: bool,
    cited_sorted: bool,
    owner_block: str,
) -> tuple[str, str] | None:
    """定义名以 ``_ArchTick`` 结尾、未被语义档引用的 INSERT。"""

    del cited_sorted, owner_block
    if cited_semantic:
        return None
    if str(entity.get("dxf") or "") != "INSERT":
        return None
    name = str(entity.get("definition_name") or "")
    if name.endswith("_ArchTick"):
        return "scaffold", f"archtick_insert:{name}"
    return None


def tick_or_bookmark_internals(
    entity: Mapping[str, Any],
    *,
    cited_semantic: bool,
    cited_sorted: bool,
    owner_block: str,
) -> tuple[str, str] | None:
    """ArchTick / 天正书签块内部笔画：尺寸或辅助碎片，不是构件。"""

    del entity, cited_sorted
    if cited_semantic:
        return None
    name = str(owner_block or "")
    if name.endswith("_ArchTick") or name == "_ArchTick":
        return "scaffold", f"archtick_internal:{name}"
    if name.endswith("_TSDBK") or name == "_TSDBK":
        return "scaffold", f"tsd_bookmark:{name}"
    return None


def leftover_dimension_block(
    entity: Mapping[str, Any],
    *,
    cited_semantic: bool,
    cited_sorted: bool,
    owner_block: str,
) -> tuple[str, str] | None:
    """未被尺寸观察引用的 *D 残件：尺寸显示块，不是平面构件。"""

    del entity, cited_sorted
    if cited_semantic:
        return None
    if owner_block == "*D" or owner_block.startswith("*D"):
        return "scaffold", f"dimension_block:{owner_block}"
    return None


def leftover_dimension_entity(
    entity: Mapping[str, Any],
    *,
    cited_semantic: bool,
    cited_sorted: bool,
    owner_block: str,
) -> tuple[str, str] | None:
    """未被尺寸观察引用的天正尺寸残件。"""

    del cited_sorted, owner_block
    if cited_semantic:
        return None
    if str(entity.get("dxf") or "") == "TCH_DIMENSION2":
        return "scaffold", "dxf:TCH_DIMENSION2"
    return None


def leftover_tch_arrow(
    entity: Mapping[str, Any],
    *,
    cited_semantic: bool,
    cited_sorted: bool,
    owner_block: str,
) -> tuple[str, str] | None:
    """天正箭头：标注家具，不是构件。"""

    del cited_sorted, owner_block
    if cited_semantic:
        return None
    if str(entity.get("dxf") or "") == "TCH_ARROW":
        return "scaffold", "dxf:TCH_ARROW"
    return None


def sheet_packaging_insert(
    entity: Mapping[str, Any],
    *,
    cited_semantic: bool,
    cited_sorted: bool,
    owner_block: str,
) -> tuple[str, str] | None:
    """子实体过密的 INSERT：整页包装块，不是功能符号。"""

    del cited_sorted, owner_block
    if cited_semantic:
        return None
    if str(entity.get("dxf") or "") != "INSERT":
        return None
    try:
        children = int(entity.get("definition_child_count") or 0)
    except (TypeError, ValueError):
        children = 0
    if children < SHEET_PACKAGING_MIN_CHILDREN:
        return None
    name = str(entity.get("definition_name") or "")
    return "scaffold", f"sheet_packaging:{name or 'unnamed'}:{children}"


def title_frame_block(
    entity: Mapping[str, Any],
    *,
    cited_semantic: bool,
    cited_sorted: bool,
    owner_block: str,
) -> tuple[str, str] | None:
    """图签框块内框线/字：页边家具，不是正文构件。块名来自方言包。"""

    del cited_sorted, cited_semantic
    frames = get_dialect_pack().title_frame_blocks
    if owner_block in frames:
        return "decorative", f"title_block:{owner_block}"
    name = str(entity.get("definition_name") or "")
    if str(entity.get("dxf") or "") == "INSERT" and name in frames:
        return "decorative", f"title_symbol:{name}"
    return None


def stroke_only_glyph_block(
    entity: Mapping[str, Any],
    *,
    cited_semantic: bool,
    cited_sorted: bool,
    owner_block: str,
) -> tuple[str, str] | None:
    """纯笔画字块：子实体几乎全是线/弧/填，属性字极少。签章/字模，不是构件。"""

    del cited_sorted
    if cited_semantic:
        return None
    if not owner_block or is_space_owner(owner_block):
        return None
    children = _int_field(entity, "owner_content_count")
    strokes = _int_field(entity, "owner_stroke_count")
    texts = _int_field(entity, "owner_text_count")
    attribs = _int_field(entity, "owner_attrib_count")
    if children is None or strokes is None or texts is None or attribs is None:
        return None
    if children < STROKE_GLYPH_MIN_CHILDREN:
        return None
    if attribs > 0 or texts > STROKE_GLYPH_MAX_TEXT:
        return None
    if strokes / children < STROKE_GLYPH_MIN_RATIO:
        return None
    return "decorative", f"stroke_glyph:{owner_block}:{children}"


def unplaced_definition_internals(
    entity: Mapping[str, Any],
    *,
    cited_semantic: bool,
    cited_sorted: bool,
    owner_block: str,
) -> tuple[str, str] | None:
    """从未被 INSERT、也未被分拣档引用的块定义内部：零实例，拓扑上已死。

    页上嵌套出现过的（cited_sorted）不判死——INSERT 计数会漏掉嵌套引用。
    """

    if cited_semantic or cited_sorted:
        return None
    if not owner_block or is_space_owner(owner_block):
        return None
    inserts = _int_field(entity, "owner_insert_count")
    if inserts is None or inserts > 0:
        return None
    return "scaffold", f"unplaced_definition:{owner_block}"


def definition_space_only(
    entity: Mapping[str, Any],
    *,
    cited_semantic: bool,
    cited_sorted: bool,
    owner_block: str,
) -> tuple[str, str] | None:
    """块定义内、CAD-IR 未展开成 occurrence、也未被引用：只有 INSERT 在图面上。"""

    if cited_semantic or cited_sorted:
        return None
    if not owner_block or is_space_owner(owner_block):
        return None
    occ = _int_field(entity, "occurrence_count")
    if occ is None or occ > 0:
        return None
    return "scaffold", f"definition_space:{owner_block}"


DISPOSITION_RULES.append(logo_block_entities)
DISPOSITION_RULES.append(anonymous_star_u)
DISPOSITION_RULES.append(scaffold_dxf_entities)
DISPOSITION_RULES.append(free_archtick_insert)
DISPOSITION_RULES.append(tick_or_bookmark_internals)
DISPOSITION_RULES.append(leftover_dimension_block)
DISPOSITION_RULES.append(leftover_dimension_entity)
DISPOSITION_RULES.append(leftover_tch_arrow)
DISPOSITION_RULES.append(sheet_packaging_insert)
DISPOSITION_RULES.append(title_frame_block)
DISPOSITION_RULES.append(stroke_only_glyph_block)
DISPOSITION_RULES.append(unplaced_definition_internals)
DISPOSITION_RULES.append(definition_space_only)
