"""回路符号身份（制图约定，不是某张电施图的配方）。

灯具 / 开关 / 插座成立，当且仅当同时满足：

1. 图例图形对上：平面符号的图形差与本页图例样品同一签名。
2. 回路或设备编号落在符号规定位置：正中，或旁注；以本页已成立设备的共识为准。
3. 没有编号就不是设备。空符号、同形空位、图层 LIGHT 都不继承编号。
4. 只用规定位置绑定。禁止就近文字、禁止就近对象回退。
5. 图层名、颜色、线型名只是编码。LIGHT / E-LITE / 天正层名不是身份。

圆的尺度若要用，先换成图纸毫米，再走 `paper_circle_role`。
轴号泡 / 索引圈 / 详图符号是图面语法，不是电气设备。
直径是证据，不是唯一门槛；禁止写死模型毫米。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.disciplines.common import paper_circle_role, paper_diameter_mm
from cdm_ir.disciplines.electrical.rules.annotation_kinds import (
    KIND_PANEL_MARK,
    classify_annotation_kind,
)
from cdm_ir.disciplines.electrical.rules.device_kinds import (
    KIND_PANEL,
    kind_from_device_name,
)

RULE_ID = "circuit_symbol"

KIND_LAMP = "lamp"
KIND_SWITCH = "switch"
KIND_SOCKET = "socket"

_KIND_ALIASES = {
    "lamp": KIND_LAMP,
    "luminaire": KIND_LAMP,
    "light": KIND_LAMP,
    "灯": KIND_LAMP,
    "灯具": KIND_LAMP,
    "switch": KIND_SWITCH,
    "开关": KIND_SWITCH,
    "socket": KIND_SOCKET,
    "outlet": KIND_SOCKET,
    "插座": KIND_SOCKET,
    "panel": KIND_PANEL,
    "配电箱": KIND_PANEL,
}

SHARED_PAPER_ROLES = frozenset({"axis_bubble", "index_circle", "detail_symbol"})

#: 编号到符号中心的最大偏心（相对符号短边）。
MARK_CENTER_RATIO = 0.35
#: 旁注带：刚出符号本体，又未远到「就近另一只」。
MARK_SIDE_MIN_RATIO = 0.45
MARK_SIDE_MAX_RATIO = 1.8
#: 至少几只已成立设备才能形成注写位置共识。
PLACEMENT_CONSENSUS_MIN = 2

_CIRCUIT_MARK = re.compile(
    r"^(?:"
    r"[A-Za-z]{1,4}\d+[A-Za-z]?"
    r"|[A-Za-z]{1,4}-\d+"
    r"|[A-Za-z]{1,4}\d+\(\d+[A-Za-z]?\)"
    r"|\d+/[A-Za-z]{1,4}\d*"
    r"|\d+[A-Za-z]{1,4}\d*[A-Za-z]?"
    r")$"
)
_LEGEND_NOUNS = frozenset(
    {
        "灯",
        "灯具",
        "开关",
        "插座",
        "吸顶灯",
        "壁灯",
        "应急灯",
        "light",
        "switch",
        "socket",
        "luminaire",
        "outlet",
    }
)


@dataclass(frozen=True)
class CircuitDevice:
    """规则命中的一只电气设备：图例图形 + 规定位置上的回路/设备号。"""

    kind: str
    mark: str
    mark_placement: str
    symbol: Mapping[str, Any]
    mark_item: Mapping[str, Any]
    basis: str = RULE_ID

    def as_dict(self) -> dict[str, Any]:
        symbol = self.symbol
        mark = self.mark_item
        return {
            "kind": self.kind,
            "mark": self.mark,
            "mark_placement": self.mark_placement,
            "basis": self.basis,
            "center": symbol_center(symbol),
            "source_record_id": symbol.get("source_record_id"),
            "occurrence_id": symbol.get("occurrence_id"),
            "mark_source_record_id": mark.get("source_record_id"),
            "mark_occurrence_id": mark.get("occurrence_id"),
            "cad_object_ref": symbol.get("cad_object_ref"),
            "path_source_record_ids": list(mark.get("path_source_record_ids") or ()),
        }


def graphic_signature(item: Mapping[str, Any]) -> frozenset[str]:
    """只描述图形差。图层名、颜色、编号不进签名。"""

    raw = item.get("graphic") or item.get("signature") or item.get("features")
    if isinstance(raw, (set, frozenset, list, tuple)):
        return frozenset(str(token) for token in raw if str(token).strip())
    return frozenset()


def normalize_kind(value: Any) -> str | None:
    raw = str(value or "").strip()
    key = raw.lower()
    if key in _KIND_ALIASES:
        return _KIND_ALIASES[key]
    return kind_from_device_name(raw)


_UNIT_MARK = re.compile(
    r"^\d+(?:\.\d+)?(?:kW|kVA|kvar|mm|MPa|V|A)$",
    re.IGNORECASE,
)
#: 建施门窗/洞口型号不是回路号。四位洞口尺寸与 GC/MLC 同构，不是某张图的前缀。
_OPENING_TYPE = re.compile(
    r"^(?:GFM|FJM|MLC|BYC|GC|FM|MC|LC|M|C)\s*-?\s*\d{3,4}[A-Za-z]?$",
    re.IGNORECASE,
)
#: 单字母+连字符+数字是轴号/子项名，不是回路号。
_AXIS_LIKE = re.compile(r"^[A-Za-z]-\d+$")


def is_circuit_or_equipment_mark(value: Any) -> bool:
    text = str(value or "").strip()
    if not text or text.casefold() in _LEGEND_NOUNS:
        return False
    if _UNIT_MARK.match(text):
        return False
    if _OPENING_TYPE.match(text):
        return False
    if _AXIS_LIKE.match(text):
        return False
    return _CIRCUIT_MARK.match(text) is not None


def symbol_center(item: Mapping[str, Any]) -> tuple[float, float] | None:
    point = item.get("center_local") or item.get("center") or item.get("center_source")
    if isinstance(point, Sequence) and not isinstance(point, (str, bytes)) and len(point) >= 2:
        return (float(point[0]), float(point[1]))
    bbox = item.get("bbox") or item.get("source_bbox")
    if isinstance(bbox, Sequence) and not isinstance(bbox, (str, bytes)) and len(bbox) >= 4:
        return ((float(bbox[0]) + float(bbox[2])) / 2.0, (float(bbox[1]) + float(bbox[3])) / 2.0)
    return None


def symbol_size(item: Mapping[str, Any]) -> float:
    """符号自身短边。位置门槛相对它，不写死模型毫米。"""

    radius = _radius(item)
    if radius is not None:
        return 2.0 * radius
    bbox = item.get("bbox") or item.get("source_bbox")
    if isinstance(bbox, Sequence) and not isinstance(bbox, (str, bytes)) and len(bbox) >= 4:
        return min(abs(float(bbox[2]) - float(bbox[0])), abs(float(bbox[3]) - float(bbox[1])))
    return 0.0


def mark_placement(
    symbol: Mapping[str, Any],
    mark: Mapping[str, Any],
    *,
    center_ratio: float = MARK_CENTER_RATIO,
    side_min_ratio: float = MARK_SIDE_MIN_RATIO,
    side_max_ratio: float = MARK_SIDE_MAX_RATIO,
) -> str | None:
    """正中或旁注。落在带外的字不绑，即使它是最近的字。"""

    size = symbol_size(symbol)
    origin = symbol_center(symbol)
    anchor = _mark_anchor(mark)
    if size <= 0.0 or origin is None or anchor is None:
        return None
    offset = math.hypot(anchor[0] - origin[0], anchor[1] - origin[1])
    if offset <= center_ratio * size:
        return "center"
    # 指示路径对象端必须落到这只符号上，不能再吃邻灯的旁注带。
    if mark.get("object_end") is not None:
        if offset <= 0.6 * size:
            return "center"
        return None
    # 正中带与旁注带必须接上。中间留空会把压在符号边上的号丢掉。
    side_floor = min(side_min_ratio, center_ratio)
    if side_floor * size < offset <= side_max_ratio * size:
        return "side"
    return None


def is_shared_paper_circle(symbol: Mapping[str, Any], scale: float | None) -> bool:
    """轴号泡 / 索引圈 / 详图符号：纸面毫米分类，不是模型毫米门槛。"""

    if scale is None:
        return False
    try:
        scale_value = float(scale)
    except (TypeError, ValueError):
        return False
    if scale_value <= 0.0:
        return False
    radius = _radius(symbol)
    if radius is None:
        return False
    role = paper_circle_role(
        paper_diameter_mm(radius, scale_value),
        on_axis_extension=bool(symbol.get("on_axis_extension")),
    )
    return role in SHARED_PAPER_ROLES


def identify_circuit_symbols(
    symbols: Sequence[Mapping[str, Any]],
    marks: Sequence[Mapping[str, Any]],
    *,
    legends: Sequence[Mapping[str, Any]] = (),
    scale: float | None = None,
) -> list[CircuitDevice]:
    """执行回路符号身份。无图例、无号、位置不合、画法是图面语法圆的，都不成立。"""

    kind_by_signature = legend_kinds(legends)
    if not kind_by_signature:
        return []

    eligible: list[tuple[int, Mapping[str, Any], str]] = []
    for index, symbol in enumerate(symbols):
        kind = kind_for_symbol(graphic_signature(symbol), kind_by_signature)
        if kind is None:
            continue
        if is_shared_paper_circle(symbol, scale):
            continue
        eligible.append((index, symbol, kind))
    if not eligible:
        return []

    numbered = [
        (index, mark)
        for index, mark in enumerate(marks)
        if is_circuit_or_equipment_mark(mark.get("value"))
    ]
    if not numbered:
        return []

    claimed_marks: dict[int, list[int]] = {}
    claimed_symbols: dict[int, list[int]] = {}
    pair_meta: dict[tuple[int, int], tuple[Mapping[str, Any], Mapping[str, Any], str, str]] = {}
    for symbol_index, symbol, kind in eligible:
        for mark_index, mark in numbered:
            placement = mark_placement(symbol, mark)
            if placement is None:
                continue
            pair = (symbol_index, mark_index)
            pair_meta[pair] = (symbol, mark, kind, placement)
            claimed_marks.setdefault(mark_index, []).append(symbol_index)
            claimed_symbols.setdefault(symbol_index, []).append(mark_index)

    found: list[CircuitDevice] = []
    for (symbol_index, mark_index), (symbol, mark, kind, placement) in pair_meta.items():
        if len(claimed_symbols.get(symbol_index, ())) != 1:
            continue
        if len(claimed_marks.get(mark_index, ())) != 1:
            continue
        mark_text = str(mark.get("value") or "").strip()
        if classify_annotation_kind(mark_text) == KIND_PANEL_MARK:
            kind = KIND_PANEL
        found.append(
            CircuitDevice(
                kind=kind,
                mark=mark_text,
                mark_placement=placement,
                symbol=symbol,
                mark_item=mark,
            )
        )

    consensus = _placement_consensus(item.mark_placement for item in found)
    if consensus is not None:
        found = [item for item in found if item.mark_placement == consensus]
    found.sort(key=lambda item: (*(symbol_center(item.symbol) or (0.0, 0.0)), item.mark))
    return found


def kind_for_symbol(
    signature: frozenset[str],
    kind_by_signature: Mapping[frozenset[str], str],
) -> str | None:
    """平面符号可以比图例样品多一笔。只取最长且种类不冲突的覆盖。"""

    matches: list[tuple[int, str]] = []
    for legend, kind in kind_by_signature.items():
        if signature_covers(signature, legend):
            matches.append((len(legend), kind))
    if not matches:
        return None
    longest = max(item[0] for item in matches)
    kinds = {kind for length, kind in matches if length == longest}
    if len(kinds) != 1:
        return None
    return next(iter(kinds))


def signature_covers(plan: frozenset[str], legend: frozenset[str]) -> bool:
    for token in legend:
        if token in plan:
            continue
        if token == "line" and ("line" in plan or "line:2+" in plan):
            continue
        return False
    return True


def legend_kinds(legends: Sequence[Mapping[str, Any]]) -> dict[frozenset[str], str]:
    """同一签名对上两类就丢掉这一条，不是整页图例作废。

    只含圆、又被更富签名包含的样品也不是图形差：开关圆不能把灯具圆吃掉。
    """

    mapping: dict[frozenset[str], str] = {}
    conflicts: set[frozenset[str]] = set()
    for item in legends:
        kind = normalize_kind(item.get("kind") or item.get("name") or item.get("value"))
        signature = graphic_signature(item)
        if kind is None or not signature:
            continue
        current = mapping.get(signature)
        if current is None:
            mapping[signature] = kind
        elif current != kind:
            conflicts.add(signature)
    for signature in conflicts:
        mapping.pop(signature, None)
    drop = {
        signature
        for signature, kind in mapping.items()
        if any(
            other_kind != kind and signature < other
            for other, other_kind in mapping.items()
        )
    }
    for signature in drop:
        mapping.pop(signature, None)
    return mapping


_kind_for_symbol = kind_for_symbol
_legend_kinds = legend_kinds
_signature_covers = signature_covers


def _placement_consensus(placements: Iterable[str]) -> str | None:
    counts = Counter(item for item in placements if item in {"center", "side"})
    if not counts:
        return None
    kind, hits = counts.most_common(1)[0]
    if hits < PLACEMENT_CONSENSUS_MIN or hits <= sum(counts.values()) - hits:
        return None
    return kind


def _radius(item: Mapping[str, Any]) -> float | None:
    raw = item.get("radius")
    if raw is None:
        raw = item.get("radius_model_mm")
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value <= 0.0:
        return None
    return value


def _mark_anchor(mark: Mapping[str, Any]) -> tuple[float, float] | None:
    object_end = mark.get("object_end")
    if (
        isinstance(object_end, Sequence)
        and not isinstance(object_end, (str, bytes))
        and len(object_end) >= 2
    ):
        return (float(object_end[0]), float(object_end[1]))
    return symbol_center(mark)
