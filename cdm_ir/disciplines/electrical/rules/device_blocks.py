"""电气设备块身份规则（只有规则，提取器主体在 spatial/）。

三路证据的电气侧词法与闭集：

1. ATTRIB 直读——实例属性值要么命中 P8 位号语法（AL/AP/AW 系，
   复用 ``rules.annotation_kinds``，不改它），要么是图形符号旁注写的
   设备名称（GB/T 50786-2012 第 6 章：用图形符号绘制、旁注文字说明
   设备名称）。图名 / 说明 / 比例 / 纯数字按图面语法排除。
2. 图例配对——图例候选页限说明页与列表页（图例常在页角或独立
   选型表），平面确认页限 ``*_plan`` 图种。确认纪律（≥2 次平面重复）
   与结施 ``observations.block_identity`` 一致。
3. 阵列佐证——只加分不定身份，阈值在引擎层。

块名（$equip$00001421 之类）是编码不是规则，只能作 weak 线索。
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from cdm_ir.disciplines.electrical.rules.annotation_kinds import (
    KIND_PANEL_MARK,
    classify_annotation_kind,
)
from cdm_ir.disciplines.electrical.rules.device_kinds import semantic_kind
from cdm_ir.spatial.annotation_normalize import normalize_annotation_text

RULE_ID = "electrical_device_blocks"
DISCIPLINE = "electrical"

#: 平面确认页：图种词表里的电气平面族（power/lighting/weak_current/
#: lightning/fire_alarm/grounding…），`_plan` 后缀是词表语法，不是某院编码。
_PLAN_SUFFIX = "_plan"

#: ATTRIB 直读还认系统图节点：位号/名称写在符号上，不把节点抄到平面。
ATTRIB_VIEW_TYPES = frozenset({"system_diagram"})

#: 图例候选页闭集：图例在说明页页角或独立列表 / 选型表页。
LEGEND_VIEW_TYPES = frozenset({"general_notes", "schedule_or_list"})

MIN_PLAN_REPEAT = 2

IDENTITY_KIND_PANEL_TAG = "panel_tag"
IDENTITY_KIND_DEVICE_LABEL = "device_label"

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_SCALE_RE = re.compile(r"^\d+\s*:\s*\d+$")
_NUMERIC_RE = re.compile(r"^[-+±(]?[\d.,\s()]+$")
_CLAUSE_RE = re.compile(r"^\d+[、.．]")
_PAREN_NOTE_RE = re.compile(r"[（(][^）)]*[）)]$")
#: 图名 / 说明类字尾与标点：图纸语法（GB/T 50001 图名注写），非设备名。
_SHEET_TITLE_TOKENS = ("图例", "说明", "清单", "目录", "专篇", "图名")
_NOTE_PUNCT = ("。", "；", ";", "，", "、", "：", ":")
_DEVICE_LABEL_MAX_LEN = 24

#: 图形符号是简图（GB/T 4728），不是图框、签名或外参。只计绘图像。
MAX_SYMBOL_GRAPHIC_ENTITIES = 64
#: 已认定设备引用定义子实体的上限（2D 简图，宽于身份门槛）。
MAX_CITED_DEFINITION_CHILDREN = 80
_NON_GRAPHIC_DXF = frozenset(
    {"POINT", "ATTDEF", "ATTRIB", "BLOCK", "ENDBLK", "SEQEND"}
)
#: 3D / 网格不是设备简图。SOLID 是 2D 填色，可引用。
SKIP_3D_CHILD_DXF = frozenset(
    {
        "3DFACE",
        "3DSOLID",
        "BODY",
        "REGION",
        "VERTEX_2D",
        "VERTEX_MESH",
        "VERTEX_PFACE",
        "VERTEX_PFACE_FACE",
        "POLYLINE_MESH",
        "POLYLINE_PFACE",
    }
)
#: 与 disciplines.common.cad_ir_view.MAX_DEVICE_SYMBOL_SIDE 同一门槛。
MAX_DEVICE_SYMBOL_SIDE = 2500.0


def is_plan_view_type(view_type: str) -> bool:
    return str(view_type or "").endswith(_PLAN_SUFFIX)


def is_attrib_view_type(view_type: str) -> bool:
    """属性直读：平面或系统图。系统图只钉本页节点，不抄到平面。"""

    key = str(view_type or "")
    return is_plan_view_type(key) or key in ATTRIB_VIEW_TYPES


def is_legend_view_type(view_type: str) -> bool:
    return str(view_type or "") in LEGEND_VIEW_TYPES


def _core_device_name(text: str) -> str:
    """去掉末尾括注（型号/安装说明），留下设备名称本身。"""

    return _PAREN_NOTE_RE.sub("", text).strip()


def is_device_label_text(value: str) -> bool:
    """图形符号旁注写的设备名称：含汉字的短名词，图名/说明/度量除外。"""

    text = _core_device_name(normalize_annotation_text(value).replace(" ", ""))
    if not text or len(text) > _DEVICE_LABEL_MAX_LEN:
        return False
    if not _CJK_RE.search(text):
        return False
    if any(token in text for token in _SHEET_TITLE_TOKENS):
        return False
    if any(punct in text for punct in _NOTE_PUNCT):
        return False
    if _CLAUSE_RE.match(text):
        return False
    if text.endswith("图"):
        return False
    return True


def classify_attrib_identity(value: str) -> dict[str, str] | None:
    """一条属性值是不是设备身份。命中回 {kind, basis, value}，否则 None。

    位号语法强于名称注写；比例 / 纯数字 / 坐标一律不是身份。
    """

    text = normalize_annotation_text(value).strip()
    if not text:
        return None
    if _SCALE_RE.match(text) or _NUMERIC_RE.match(text):
        return None
    kind = classify_annotation_kind(text)
    if kind == KIND_PANEL_MARK:
        return {
            "kind": IDENTITY_KIND_PANEL_TAG,
            "basis": "GB/T 50786-2012 附录 A（设备文字符号）",
            "value": text,
        }
    if is_device_label_text(text):
        return {
            "kind": IDENTITY_KIND_DEVICE_LABEL,
            "basis": "GB/T 50786-2012 6.2（图形符号旁注写设备名称）",
            "value": text,
        }
    return None


def is_legend_naming_text(value: str) -> bool:
    """图例座里的样品命名文字，词法与设备名称注写同一套。"""

    return is_device_label_text(value) or classify_attrib_identity(value) is not None


def is_device_symbol_composition(composition: Mapping[str, int] | None) -> bool:
    """定义里的绘图像不超过简图尺度。图框/签名/外参过不了。"""

    graphic = 0
    for dxf, count in (composition or {}).items():
        if str(dxf or "").upper() in _NON_GRAPHIC_DXF:
            continue
        try:
            graphic += int(count)
        except (TypeError, ValueError):
            continue
    return graphic <= MAX_SYMBOL_GRAPHIC_ENTITIES


def is_device_symbol_extent(bbox: Sequence[float] | None) -> bool:
    """短边超过灯具/开关尺度的 INSERT 不是设备符号。"""

    if not isinstance(bbox, Sequence) or len(bbox) < 4:
        return True
    try:
        width = abs(float(bbox[2]) - float(bbox[0]))
        height = abs(float(bbox[3]) - float(bbox[1]))
    except (TypeError, ValueError):
        return True
    return min(width, height) <= MAX_DEVICE_SYMBOL_SIDE


def is_annotative_glyph_name(name: str) -> bool:
    """*A 是注释性字模缓存（AutoCAD 命名语法），不是设备类型。"""

    text = str(name or "")
    return text.startswith("*A") and text not in {"*MODEL_SPACE", "*PAPER_SPACE"}


def is_anonymous_shell_name(name: str) -> bool:
    """匿名壳（*A 字模 / *U 动态）的子实体不进 evidence。"""

    text = str(name or "")
    if text in {"*MODEL_SPACE", "*PAPER_SPACE"}:
        return False
    return text.startswith("*A") or text.startswith("*U")


def is_cited_definition_child_dxf(dxf: str) -> bool:
    """已认定设备可引用的定义子实体：2D 简图，不是字模零件、不是 3DFACE。"""

    key = str(dxf or "").upper()
    if key in {"BLOCK", "ENDBLK", "SEQEND", "POINT"}:
        return False
    if key in SKIP_3D_CHILD_DXF:
        return False
    return True


def is_device_symbol_definition(record: Mapping[str, Any] | None) -> bool:
    """定义可以当设备符号：不是字模，绘图像不超过简图尺度。"""

    if record is None:
        return True
    if is_annotative_glyph_name(str(record.get("name") or "")):
        return False
    return is_device_symbol_composition(record.get("composition"))
