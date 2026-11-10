"""图签识别证据阶梯：第 2/3/4 级（docs/discuss.md 7.4 共识的落地）。

第一级（属性块直读）保留在 builder.py，不在本模块。本模块提供：

- **第二级 跨页结构交集（主力，零先验）**：每页实体按图框右下角锚点做
  相对坐标归一（毫米，兼容混排幅面），实体指纹 = 类型 + 量化位置 + 量化
  尺寸 (+ 文字内容)。跨页投票 ≥80% 页命中 → 模板层（图签线框 + 固定
  标签字），其余 → 内容层（每页各异的字段值）。模板层内命中字段词表
  （图号/图纸名称/比例/…）的固定文字即字段槽锚点；每页在槽右侧（次选
  下方）最近的内容文字即该字段的值。图纸目录图号做定标校验：解出的
  图号命中目录才算 evidenced。全程确定性代码。
- **第三级 形状指纹单页兜底**：跨页交集不可用（<3 页）时，按"右下角/底栏
  贴边 × 正交短线密集网格簇 × 字段词表命中≥2"定位图签区，再用同一套
  标签→值确定性配对读内容。
- **第四级 LLM 归位**：图签区框定后，区域内文字按坐标网格排版交 LLM
  组织成字段。LLM 只做文字→字段归位、不做区域检测；输出过防伪：字段值
  必须逐字来自区域内被引用文字，否则拒收。

坐标系约定：所有相对坐标以图框**右下角**为原点（x 负向左、y 正向上），
单位毫米（sheet-package 的 bbox_sheet_mm 已按出图比例归一）。
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from .reconciliation import normalize_drawing_number


TEXT_DXF_TYPES = {"TEXT", "MTEXT", "ATTRIB"}
# ATTDEF 是块定义残影（默认值"-"与 ATTRIB 同位叠放），不参与内容读取。
CONTENT_EXCLUDED_DXF = {"ATTDEF"}

# 跨页投票：指纹命中页数 / 总页数 ≥ 该阈值 → 模板层（首页会签栏等差异被吸收）。
DEFAULT_INVARIANT_PAGE_RATIO = 0.8
# 指纹坐标/尺寸量化步长（mm）：吸收浮点噪声，同时保持 1mm 级分辨力。
FINGERPRINT_GRID_MM = 1.0
# 跨页交集要求的最少页数；不足走第三级单页兜底。
MIN_PAGES_FOR_INTERSECTION = 3

# 字段词表：归一化标签原文（去空白）→ 字段名。exact match，防止误吞值文字。
FIELD_LABELS: Dict[str, str] = {
    "图号": "drawing_number",
    "图纸编号": "drawing_number",
    "图名": "title",
    "图纸名称": "title",
    "比例": "scale",
    "日期": "date",
    "专业": "discipline",
    "阶段": "stage",
    "版次": "version",
    "工程名称": "project_name",
    "建设单位": "client",
    "子项名称": "sub_project_name",
    "工程编号": "project_no",
    "子项编号": "sub_project_no",
    "设计": "designer",
    "校对": "checker",
    "审核": "verifier",
    "审定": "approver",
    "项目负责人": "project_manager",
    "专业负责人": "discipline_manager",
}
# 第三级内容指纹关键词（词表命中 ≥2 即认为区域含图签语义）。
REGION_KEYWORDS = ("图号", "图名", "图纸名称", "比例", "设计", "校对", "审核")
# 英文副标签（Drawing No. / Scale …）：模板层里的纯英文注记不作为字段值。
ENGLISH_SUBLABEL_RE = re.compile(r"^[A-Za-z][A-Za-z .\-]*$")

# 槽配对几何参数（mm）——默认方言（标签左、值右）的标定值
ROW_BAND_MM = 3.5          # 值与标签行的中心线纵向容差
RIGHT_GAP_MAX_MM = 120.0   # 槽向右搜索的最大横向距离
BELOW_GAP_MAX_MM = 12.0    # 次选：标签正下方搜索的最大纵向距离

LADDER_TASK = "title_block_field_organization"
EVIDENCE_CROSS_SHEET = "evidenced_cross_sheet_invariance"
EVIDENCE_FEATURE = "evidenced_feature"
EVIDENCE_LLM = "llm_organized"

# 核心三字段：profile 竞争的过门槛以此计数（其余字段只加权、不定胜负）。
CORE_FIELDS = ("drawing_number", "title", "scale")


# ---------------------------------------------------------------------------
# 院方言档案（DialectProfile）：图签栏样式是标定数据，不是代码分支
# ---------------------------------------------------------------------------
#
# 一个 profile 描述一种图签栏的「标签→值」锚点几何（纸面毫米）与标签词表
# 扩充。多个 profile 平权注册进 DIALECT_PROFILES，逐 profile 对同一批页面
# 做确定性配对并按证据打分，取最高且过门槛者；全程不允许出现院名 / 文件名
# 判断，图层名只作弱证据加分、绝不作门槛。
#
# 第三个院接入时只需要新增一条 DialectProfile 标定数据（几何 + 词表 +
# 可选图层弱提示），不改任何配对 / 打分代码。


@dataclass(frozen=True)
class DialectProfile:
    """一种图签栏方言的标定档案（全部量在纸面毫米、图框右下角坐标系）。"""

    profile_id: str
    description: str
    # 槽值搜索方向的先后次序，取值 "right" / "below"
    value_directions: Tuple[str, ...] = ("right", "below")
    row_band_mm: float = ROW_BAND_MM
    right_gap_max_mm: float = RIGHT_GAP_MAX_MM
    below_gap_max_mm: float = BELOW_GAP_MAX_MM
    # 院方言补充标签（归一化标签 → 字段名）；基础词表共享 FIELD_LABELS。
    extra_field_labels: Tuple[Tuple[str, str], ...] = ()
    # 弱证据：值实体图层名含任一子串时加分（封顶），缺失或不符不扣分。
    layer_hint_substrings: Tuple[str, ...] = ()
    # 过门槛：整组页面至少配出的核心字段对数（低于此不得当选）。
    min_core_pairs: int = 1

    def field_labels(self) -> Dict[str, str]:
        labels = dict(FIELD_LABELS)
        labels.update(dict(self.extra_field_labels))
        return labels


# 标签左、值右同行：在测试图与示例工程四专业图纸上实测——
# 标签列距右下角约 32–90mm，值距标签右缘 ≤120mm，行带 3.5mm。
PROFILE_LABEL_LEFT_VALUE_RIGHT = DialectProfile(
    profile_id="label_left_value_right",
    description="标签在左、值在右同行（图签实测标定）",
    value_directions=("right", "below"),
    layer_hint_substrings=("图签", "TITLE"),
)

# 标签上、值下（竖排图签栏）：值在标签正下方的窄格里，右侧同行没有值。
# 该结构在部分设计院的底栏式图签中常见；按合成布局标定，作为第二方言
# 平权参与竞争——证据不命中时它自然得不了分，不需要任何 if 分支。
PROFILE_LABEL_OVER_VALUE = DialectProfile(
    profile_id="label_over_value",
    description="标签在上、值在下（竖排图签栏方言）",
    value_directions=("below", "right"),
    right_gap_max_mm=60.0,
    below_gap_max_mm=18.0,
)

DIALECT_PROFILES: Tuple[DialectProfile, ...] = (
    PROFILE_LABEL_LEFT_VALUE_RIGHT,
    PROFILE_LABEL_OVER_VALUE,
)


# ---------------------------------------------------------------------------
# 数据装载与归一化
# ---------------------------------------------------------------------------


@dataclass
class PageEntities:
    """一页内容包在右下角锚点坐标系下的实体视图。"""

    sheet_id: str
    drawing_number: str          # 仅作对照参考，阶梯本身不使用
    width_mm: float
    height_mm: float
    entities: List[Dict[str, Any]] = field(default_factory=list)


def normalise_label(text: str) -> str:
    """标签归一化：去所有空白（含全角），供 FIELD_LABELS exact match。"""

    return re.sub(r"[\s\u3000]+", "", str(text or ""))


def load_texts_by_handle(path: Union[str, Path]) -> Dict[str, Dict[str, Any]]:
    """handle → {text, dxf, source_record_id}。

    支持两种输入：source_records.jsonl（typed source facts 原始流）或
    预抽取的 entity_texts.jsonl（handle/dxf/text/source_record_id 平铺）。
    """

    result: Dict[str, Dict[str, Any]] = {}
    for record in _read_jsonl(path):
        handle = str(record.get("handle") or "")
        if not handle:
            continue
        if "payload" in record:  # source_records.jsonl 形态
            payload = record.get("payload") or {}
            kind = str(payload.get("kind") or "")
            if kind in {"TextPayload", "AttributePayload"}:
                text = str(payload.get("value") or "")
            elif kind == "MTextPayload":
                text = str(payload.get("contents") or "")
            elif kind == "AttributeDefinitionPayload":
                text = str(payload.get("default_value") or "")
            else:
                continue
            result[handle] = {
                "text": text,
                "dxf": str(record.get("dxf_type") or ""),
                "source_record_id": record.get("source_record_id"),
            }
        elif "text" in record:  # entity_texts.jsonl 形态
            result[handle] = {
                "text": str(record.get("text") or ""),
                "dxf": str(record.get("dxf") or ""),
                "source_record_id": record.get("source_record_id"),
            }
    return result


def load_page(
    package: Mapping[str, Any],
    texts_by_handle: Mapping[str, Mapping[str, Any]],
) -> Optional[PageEntities]:
    """内容包 → 右下角锚点实体视图；缺 sheet_mm_size（无比例）返回 None。"""

    size = package.get("sheet_mm_size")
    if not size or len(size) < 2:
        return None
    width, height = float(size[0]), float(size[1])
    page = PageEntities(
        sheet_id=str(package.get("sheet_id") or ""),
        drawing_number=str(package.get("drawing_number") or ""),
        width_mm=width,
        height_mm=height,
    )
    for entity in package.get("entities") or []:
        bbox = entity.get("bbox_sheet_mm")
        if not bbox or len(bbox) < 4:
            continue
        dxf = str(entity.get("dxf") or "")
        rel = (
            round(float(bbox[0]) - width, 2),
            round(float(bbox[1]), 2),
            round(float(bbox[2]) - width, 2),
            round(float(bbox[3]), 2),
        )
        text_meta = texts_by_handle.get(str(entity.get("handle") or ""))
        item: Dict[str, Any] = {
            "instance_id": entity.get("instance_id"),
            "handle": str(entity.get("handle") or ""),
            "dxf": dxf,
            "layer": str(entity.get("layer") or ""),
            "rel_bbox": rel,
            "is_text": dxf in TEXT_DXF_TYPES or dxf == "ATTDEF",
        }
        if item["is_text"]:
            item["text"] = str((text_meta or {}).get("text") or "")
            item["source_record_id"] = (text_meta or {}).get("source_record_id")
        page.entities.append(item)
    return page


# ---------------------------------------------------------------------------
# 第二级：跨页结构交集（模板层/内容层分离）
# ---------------------------------------------------------------------------


def entity_fingerprint(
    entity: Mapping[str, Any], *, grid: float = FINGERPRINT_GRID_MM
) -> Tuple:
    """实体指纹：类型 + 右下角锚点量化位置 + 量化尺寸 (+ 文字内容)。"""

    x0, y0, x1, y1 = entity["rel_bbox"]
    return (
        entity["dxf"],
        round(x0 / grid),
        round(y0 / grid),
        round((x1 - x0) / grid),
        round((y1 - y0) / grid),
        str(entity.get("text") or "") if entity.get("is_text") else "",
    )


def cross_sheet_intersection(
    pages: Sequence[PageEntities],
    *,
    min_page_ratio: float = DEFAULT_INVARIANT_PAGE_RATIO,
    grid: float = FINGERPRINT_GRID_MM,
) -> Dict[str, Any]:
    """跨页投票分离模板层与内容层。

    返回 ``{"invariant_fingerprints", "pages": {sheet_id: {"template": [...],
    "content": [...]}}, "stats"}``。同页重复指纹只计一票。
    """

    page_count = len(pages)
    votes: Counter = Counter()
    for page in pages:
        seen = {entity_fingerprint(entity, grid=grid) for entity in page.entities}
        votes.update(seen)
    threshold = max(2, int(round(min_page_ratio * page_count)))
    invariant = {fp for fp, count in votes.items() if count >= threshold}

    per_page: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
    for page in pages:
        template: List[Dict[str, Any]] = []
        content: List[Dict[str, Any]] = []
        for entity in page.entities:
            if entity_fingerprint(entity, grid=grid) in invariant:
                template.append(entity)
            else:
                content.append(entity)
        per_page[page.sheet_id] = {"template": template, "content": content}

    return {
        "invariant_fingerprints": invariant,
        "pages": per_page,
        "stats": {
            "page_count": page_count,
            "vote_threshold_pages": threshold,
            "invariant_fingerprint_count": len(invariant),
            "distinct_fingerprint_count": len(votes),
            "template_entity_counts": {
                sheet_id: len(layers["template"]) for sheet_id, layers in per_page.items()
            },
            "content_entity_counts": {
                sheet_id: len(layers["content"]) for sheet_id, layers in per_page.items()
            },
        },
    }


def _bbox_union(bboxes: Iterable[Sequence[float]]) -> Optional[List[float]]:
    boxes = list(bboxes)
    if not boxes:
        return None
    return [
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    ]


def _dense_component_region(
    entities: Sequence[Mapping[str, Any]],
    *,
    cell_mm: float,
    min_cell_count: int,
    keyword_texts: Sequence[Mapping[str, Any]],
) -> Optional[List[float]]:
    """网格密度 + 连通域：返回含字段关键词最多、最贴右下角的密集簇 bbox。"""

    cells: Counter = Counter()
    for entity in entities:
        x0, y0, x1, y1 = entity["rel_bbox"]
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        cells[(int(cx // cell_mm), int(cy // cell_mm))] += 1
    dense = {cell for cell, count in cells.items() if count >= min_cell_count}
    if not dense:
        return None

    # 8 邻域连通域
    components: List[set] = []
    remaining = set(dense)
    while remaining:
        seed = remaining.pop()
        component = {seed}
        frontier = [seed]
        while frontier:
            cx, cy = frontier.pop()
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    neighbour = (cx + dx, cy + dy)
                    if neighbour in remaining:
                        remaining.remove(neighbour)
                        component.add(neighbour)
                        frontier.append(neighbour)
        components.append(component)

    def component_bbox(component: set) -> List[float]:
        return [
            min(c[0] for c in component) * cell_mm,
            min(c[1] for c in component) * cell_mm,
            (max(c[0] for c in component) + 1) * cell_mm,
            (max(c[1] for c in component) + 1) * cell_mm,
        ]

    def keyword_hits(bbox: Sequence[float]) -> int:
        hits = 0
        for item in keyword_texts:
            x0, y0, x1, y1 = item["rel_bbox"]
            if bbox[0] <= (x0 + x1) / 2 <= bbox[2] and bbox[1] <= (y0 + y1) / 2 <= bbox[3]:
                hits += 1
        return hits

    def corner_distance(bbox: Sequence[float]) -> float:
        # 右下角原点 (0,0)：取簇 bbox 距原点的最近距离
        dx = 0.0 if bbox[0] <= 0.0 <= bbox[2] else min(abs(bbox[0]), abs(bbox[2]))
        dy = 0.0 if bbox[1] <= 0.0 <= bbox[3] else min(abs(bbox[1]), abs(bbox[3]))
        return (dx * dx + dy * dy) ** 0.5

    scored = sorted(
        components,
        key=lambda comp: (
            -keyword_hits(component_bbox(comp)),
            corner_distance(component_bbox(comp)),
            -len(comp),
        ),
    )
    best = component_bbox(scored[0])
    # 略作外扩，吸收贴边文字
    return [best[0] - cell_mm / 2, best[1] - cell_mm / 2, best[2] + cell_mm / 2, best[3] + cell_mm / 2]


def detect_title_region_cross_sheet(
    intersection: Mapping[str, Any],
    pages: Sequence[PageEntities],
    *,
    cell_mm: float = 20.0,
    min_cell_count: int = 1,
) -> Optional[List[float]]:
    """第二级图签区：模板层实体的右下角密集簇（含字段关键词最多者）。"""

    reference = pages[0]
    template = intersection["pages"][reference.sheet_id]["template"]
    keyword_texts = [
        entity
        for entity in template
        if entity.get("is_text")
        and normalise_label(entity.get("text", "")) in FIELD_LABELS
    ]
    return _dense_component_region(
        template,
        cell_mm=cell_mm,
        min_cell_count=min_cell_count,
        keyword_texts=keyword_texts,
    )


# ---------------------------------------------------------------------------
# 字段槽：标签锚点 + 逐页值配对（确定性）
# ---------------------------------------------------------------------------


def _in_region(entity: Mapping[str, Any], region: Sequence[float]) -> bool:
    x0, y0, x1, y1 = entity["rel_bbox"]
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    return region[0] <= cx <= region[2] and region[1] <= cy <= region[3]


def find_field_slots(
    label_entities: Sequence[Mapping[str, Any]],
    region: Sequence[float],
    labels: Optional[Mapping[str, str]] = None,
) -> List[Dict[str, Any]]:
    """区域内命中词表的标签文字 → 字段槽（同字段多标签保左上者）。

    ``labels`` 缺省为共享词表 FIELD_LABELS；profile 竞争时传入
    ``profile.field_labels()``（共享词表 + 院方言补充标签）。
    """

    vocabulary = FIELD_LABELS if labels is None else labels
    slots: Dict[Tuple[str, Tuple], Dict[str, Any]] = {}
    for entity in label_entities:
        if not entity.get("is_text") or entity["dxf"] in CONTENT_EXCLUDED_DXF:
            continue
        if not _in_region(entity, region):
            continue
        fieldname = vocabulary.get(normalise_label(entity.get("text", "")))
        if not fieldname:
            continue
        key = (fieldname, tuple(round(v, 1) for v in entity["rel_bbox"]))
        slots[key] = {
            "field": fieldname,
            "label_text": entity.get("text", ""),
            "label_rel_bbox": list(entity["rel_bbox"]),
        }
    # 同字段可能有多个标签实例（如"图名"与"图纸名称"）：全部保留为独立槽，
    # 值配对后同字段取"配到值"的那个槽。
    return sorted(slots.values(), key=lambda s: (s["field"], -s["label_rel_bbox"][3]))


def _is_value_candidate(entity: Mapping[str, Any]) -> bool:
    if not entity.get("is_text") or entity["dxf"] in CONTENT_EXCLUDED_DXF:
        return False
    text = str(entity.get("text") or "").strip()
    if not text or text == "-":
        return False
    if normalise_label(text) in FIELD_LABELS:
        return False
    if ENGLISH_SUBLABEL_RE.fullmatch(text.strip()):
        return False
    return True


def _value_right_of_label(
    label_bbox: Sequence[float],
    candidates: Sequence[Mapping[str, Any]],
    *,
    row_band_mm: float,
    right_gap_max_mm: float,
) -> Optional[Mapping[str, Any]]:
    lx0, ly0, lx1, ly1 = label_bbox
    label_cy = (ly0 + ly1) / 2.0
    hits = [
        entity
        for entity in candidates
        if entity["rel_bbox"][0] >= lx0 + (lx1 - lx0) * 0.5
        and entity["rel_bbox"][0] - lx1 <= right_gap_max_mm
        and abs((entity["rel_bbox"][1] + entity["rel_bbox"][3]) / 2.0 - label_cy)
        <= row_band_mm
    ]
    return min(hits, key=lambda e: e["rel_bbox"][0]) if hits else None


def _value_below_label(
    label_bbox: Sequence[float],
    candidates: Sequence[Mapping[str, Any]],
    *,
    below_gap_max_mm: float,
) -> Optional[Mapping[str, Any]]:
    lx0, ly0, lx1, _ly1 = label_bbox
    hits = [
        entity
        for entity in candidates
        if entity["rel_bbox"][3] <= ly0
        and ly0 - entity["rel_bbox"][3] <= below_gap_max_mm
        and not (entity["rel_bbox"][2] < lx0 or entity["rel_bbox"][0] > lx1)
    ]
    return max(hits, key=lambda e: e["rel_bbox"][3]) if hits else None


def pair_slot_values(
    slots: Sequence[Mapping[str, Any]],
    page_texts: Sequence[Mapping[str, Any]],
    region: Sequence[float],
    profile: Optional[DialectProfile] = None,
) -> Dict[str, Dict[str, Any]]:
    """逐槽找值：按 profile 声明的方向次序搜索（缺省＝标签右侧优先、正下次选）。"""

    active = profile or PROFILE_LABEL_LEFT_VALUE_RIGHT
    candidates = [
        entity
        for entity in page_texts
        if _is_value_candidate(entity) and _in_region(entity, region)
    ]
    fields: Dict[str, Dict[str, Any]] = {}
    for slot in slots:
        chosen: Optional[Mapping[str, Any]] = None
        basis = ""
        for direction in active.value_directions:
            if direction == "right":
                chosen = _value_right_of_label(
                    slot["label_rel_bbox"],
                    candidates,
                    row_band_mm=active.row_band_mm,
                    right_gap_max_mm=active.right_gap_max_mm,
                )
                basis = "right_of_label"
            elif direction == "below":
                chosen = _value_below_label(
                    slot["label_rel_bbox"],
                    candidates,
                    below_gap_max_mm=active.below_gap_max_mm,
                )
                basis = "below_label"
            if chosen is not None:
                break
        if chosen is None:
            continue
        existing = fields.get(slot["field"])
        if existing is not None:
            continue  # 首个（最上方标签）已配到值
        fields[slot["field"]] = {
            "value": str(chosen.get("text") or "").strip(),
            "basis": basis,
            "label_text": slot["label_text"],
            "evidence": {
                "handle": chosen.get("handle"),
                "instance_id": chosen.get("instance_id"),
                "source_record_id": chosen.get("source_record_id"),
                "layer": chosen.get("layer"),
            },
        }
    return fields


# ---------------------------------------------------------------------------
# profile 竞争：逐 profile 确定性配对 → 证据打分 → 取最高且过门槛者
# ---------------------------------------------------------------------------

# 打分权重：核心字段是主证据；图号命中目录 / 比例文字可解析是强旁证；
# 图层提示只是弱证据（单页封顶），永远不构成门槛。
_SCORE_CORE_PAIR = 1.0
_SCORE_OTHER_PAIR = 0.25
_SCORE_DIRECTORY_HIT = 1.0
_SCORE_SCALE_PARSED = 1.0
_SCORE_LAYER_HINT = 0.25
_SCORE_LAYER_HINT_CAP = 2.0


def score_profile_pairing(
    profile: DialectProfile,
    fields_by_page: Mapping[str, Mapping[str, Mapping[str, Any]]],
    *,
    directory_set: frozenset = frozenset(),
) -> Dict[str, Any]:
    """一个 profile 在一组页面上的证据得分（确定性，可复算）。"""

    score = 0.0
    core_pairs = 0
    other_pairs = 0
    directory_hits = 0
    scale_parsed = 0
    layer_hint_bonus = 0.0
    for fields in fields_by_page.values():
        for fieldname, item in fields.items():
            value = str(item.get("value") or "").strip()
            if not value:
                continue
            if fieldname in CORE_FIELDS:
                score += _SCORE_CORE_PAIR
                core_pairs += 1
            else:
                score += _SCORE_OTHER_PAIR
                other_pairs += 1
            if fieldname == "drawing_number" and directory_set:
                if normalize_drawing_number(value) in directory_set:
                    score += _SCORE_DIRECTORY_HIT
                    directory_hits += 1
            if fieldname == "scale" and scale_text_parses(value):
                score += _SCORE_SCALE_PARSED
                scale_parsed += 1
            layer = str((item.get("evidence") or {}).get("layer") or "")
            if layer and any(
                hint.casefold() in layer.casefold()
                for hint in profile.layer_hint_substrings
            ):
                if layer_hint_bonus < _SCORE_LAYER_HINT_CAP:
                    layer_hint_bonus += _SCORE_LAYER_HINT
    score += layer_hint_bonus
    return {
        "score": round(score, 3),
        "core_pairs": core_pairs,
        "other_pairs": other_pairs,
        "directory_hits": directory_hits,
        "scale_parsed": scale_parsed,
        "layer_hint_bonus": round(layer_hint_bonus, 3),
        "qualified": score > 0 and core_pairs >= profile.min_core_pairs,
    }


def compete_profiles(
    profiles: Sequence[DialectProfile],
    *,
    pages: Sequence[PageEntities],
    label_entities: Sequence[Mapping[str, Any]],
    region: Sequence[float],
    directory_numbers: Sequence[str] = (),
) -> Dict[str, Any]:
    """多 profile 平权竞争：各自配对、各自打分，取最高且过门槛者。

    返回 ``{"winner": profile_id|None, "scores": {...}, "slots": 胜者槽,
    "fields_by_page": 胜者逐页字段}``。同分取注册序在前者（确定性）。
    """

    directory_set = frozenset(
        normalize_drawing_number(number)
        for number in directory_numbers
        if str(number).strip()
    )
    scores: Dict[str, Dict[str, Any]] = {}
    winner: Optional[DialectProfile] = None
    winner_result: Optional[Dict[str, Any]] = None
    winner_slots: List[Dict[str, Any]] = []
    winner_fields: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for profile in profiles:
        slots = find_field_slots(label_entities, region, labels=profile.field_labels())
        fields_by_page: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for page in pages:
            page_texts = [e for e in page.entities if e.get("is_text")]
            fields_by_page[page.sheet_id] = pair_slot_values(
                slots, page_texts, region, profile=profile
            )
        verdict = score_profile_pairing(
            profile, fields_by_page, directory_set=directory_set
        )
        scores[profile.profile_id] = verdict
        if not verdict["qualified"]:
            continue
        if winner_result is None or verdict["score"] > winner_result["score"]:
            winner = profile
            winner_result = verdict
            winner_slots = slots
            winner_fields = fields_by_page
    if winner is None:
        return {"winner": None, "scores": scores, "slots": [], "fields_by_page": {}}
    return {
        "winner": winner.profile_id,
        "scores": scores,
        "slots": winner_slots,
        "fields_by_page": winner_fields,
    }


# ---------------------------------------------------------------------------
# 比例来源审计：数值解析单一出处在 primitives.coords.parse_sheet_scale
# ---------------------------------------------------------------------------

SCALE_SOURCE_TITLE_TEXT = "title_block_text"
SCALE_SOURCE_FRAME_PAPER = "frame_paper_match"
SCALE_SOURCE_FRAME_SPEC = "frame_spec_ratio"
SCALE_SOURCE_FALLBACK = "fallback"

# 探针 frame_spec：比值故意取不可能出现的数，用于区分「文字分支解析成功」
# 与「落到 frame_spec / 默认回退」——不在本模块另写 1:N 正则。
_SCALE_PROBE_RATIO = 987654321.0
_SCALE_PROBE_SPEC = {"width": 1.0, "scaled_width": _SCALE_PROBE_RATIO}


def scale_text_parses(text: Any) -> bool:
    """比例文字能否被 parse_sheet_scale 的文字分支解析（不另写正则）。"""

    from cdm_ir.primitives.coords import parse_sheet_scale

    probed = parse_sheet_scale({"scale": text, "frame_spec": dict(_SCALE_PROBE_SPEC)})
    return probed != _SCALE_PROBE_RATIO


def resolve_sheet_scale(context: Mapping[str, Any]) -> Tuple[float, str]:
    """(出图比例, 来源标记)。数值一律来自 parse_sheet_scale，本函数只定来源。

    来源闭集：``title_block_text``（图签比例文字解析成功）、
    ``frame_paper_match``（图框按标准幅面量出的 plot_scale）、
    ``frame_spec_ratio``（图框宽度比推得）、``fallback``（落到
    DEFAULT_SHEET_SCALE 默认值——必须被审计计数，不允许静默）。
    """

    from cdm_ir.primitives.coords import parse_sheet_scale

    value = parse_sheet_scale(context)
    if scale_text_parses(context.get("scale")):
        return value, SCALE_SOURCE_TITLE_TEXT
    try:
        if float(context.get("plot_scale") or 0.0) > 0:
            return value, SCALE_SOURCE_FRAME_PAPER
    except (TypeError, ValueError):
        pass
    spec = (
        context.get("frame_spec")
        if isinstance(context.get("frame_spec"), Mapping)
        else {}
    )
    width = spec.get("width") if isinstance(spec, Mapping) else None
    scaled = spec.get("scaled_width") if isinstance(spec, Mapping) else None
    try:
        # 与 parse_sheet_scale 的 frame_spec 分支同构的存在性检查（只判来源，
        # 不重算数值）。
        if width and scaled and float(width) > 0:
            return value, SCALE_SOURCE_FRAME_SPEC
    except (TypeError, ValueError):
        pass
    return value, SCALE_SOURCE_FALLBACK


# ---------------------------------------------------------------------------
# 第三级：形状指纹单页兜底
# ---------------------------------------------------------------------------


def detect_title_region_single_page(
    page: PageEntities,
    *,
    cell_mm: float = 20.0,
    min_cell_count: int = 4,
    min_cells: int = 6,
    min_keyword_hits: int = 2,
    edge_margin_mm: float = 30.0,
) -> Optional[List[float]]:
    """单页图签区：正交短线密集网格簇 × 贴右/底边 × 字段词表命中。"""

    line_like = [
        entity
        for entity in page.entities
        if entity["dxf"] in {"LINE", "LWPOLYLINE", "POLYLINE"}
        and max(
            entity["rel_bbox"][2] - entity["rel_bbox"][0],
            entity["rel_bbox"][3] - entity["rel_bbox"][1],
        )
        <= 250.0
    ]
    label_texts = [
        entity
        for entity in page.entities
        if entity.get("is_text")
        and normalise_label(entity.get("text", "")) in FIELD_LABELS
    ]
    if not line_like or not label_texts:
        return None

    cells: Counter = Counter()
    for entity in line_like:
        x0, y0, x1, y1 = entity["rel_bbox"]
        cells[(int(((x0 + x1) / 2) // cell_mm), int(((y0 + y1) / 2) // cell_mm))] += 1
    dense = {cell for cell, count in cells.items() if count >= min_cell_count}
    if len(dense) < min_cells:
        return None

    region = _dense_component_region(
        line_like,
        cell_mm=cell_mm,
        min_cell_count=min_cell_count,
        keyword_texts=label_texts,
    )
    if region is None:
        return None
    # 位置先验：簇必须贴内框右边或底边
    touches_right = region[2] >= -edge_margin_mm
    touches_bottom = region[1] <= edge_margin_mm
    if not (touches_right or touches_bottom):
        return None
    hits = sum(
        1
        for entity in label_texts
        if _in_region(entity, region)
        and normalise_label(entity.get("text", ""))[:2] in {k[:2] for k in REGION_KEYWORDS}
    )
    if hits < min_keyword_hits:
        return None
    return region


# ---------------------------------------------------------------------------
# 第四级：LLM 归位（文字→字段，防伪逐字校验）
# ---------------------------------------------------------------------------

LLM_TARGET_FIELDS = (
    "drawing_number",
    "title",
    "scale",
    "date",
    "discipline",
    "stage",
    "version",
    "designer",
)


def format_region_texts_for_llm(
    page: PageEntities,
    region_texts: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """区域文字按坐标网格排版为证据行（行按 y 降序、列按 x 升序）。"""

    rows = sorted(
        (e for e in region_texts if _is_value_candidate(e) or normalise_label(e.get("text", "")) in FIELD_LABELS),
        key=lambda e: (-round((e["rel_bbox"][1] + e["rel_bbox"][3]) / 2.0, 0), e["rel_bbox"][0]),
    )
    evidence = []
    for index, entity in enumerate(rows):
        evidence.append(
            {
                "evidence_id": f"{page.sheet_id}#t{index}",
                "x_mm": round(entity["rel_bbox"][0], 1),
                "y_mm": round(entity["rel_bbox"][1], 1),
                "text": str(entity.get("text") or "").strip(),
                "source_record_id": entity.get("source_record_id"),
            }
        )
    return {"sheet_id": page.sheet_id, "texts": evidence}


def build_llm_prompt(pages_payload: Sequence[Mapping[str, Any]]) -> str:
    prompt_input = {
        "task": LADDER_TASK,
        "instructions": [
            "输入是若干页图纸图签区域内的全部文字，已按坐标排版（y 大在上、x 小在左，右下角为原点）。",
            "请模拟工程师读图签的动作，把每页文字归位到字段。",
            "为每页每个可解字段输出一个 proposal：field 取 '<sheet_id>|<字段名>'，字段名限于: "
            + ", ".join(LLM_TARGET_FIELDS) + "。",
            "value_json 为 JSON 编码字符串：可解时 {\"value\": \"字段值原文\"}，证据不足时 {\"state\": \"unknown\"}。",
            "字段值必须逐字等于该页 texts 中某条 text（不得改写、拼接或翻译）；evidence_refs 填所用文字的 evidence_id。",
            "标签文字（如 图号/比例/Drawing No.）本身不是字段值。",
            "宁可 unknown，不得编造。",
        ],
        "pages": pages_payload,
    }
    return (
        "请执行下面的图签文字字段归位任务，并严格按输出Schema返回JSON：\n"
        + json.dumps(prompt_input, ensure_ascii=False, indent=2)
    )


def validate_llm_fields(
    decoded: Optional[Mapping[str, Any]],
    pages_payload: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """防伪：字段值必须逐字等于被引用 evidence_id 的文字。返回逐页字段与审计。"""

    texts_by_page: Dict[str, Dict[str, str]] = {
        payload["sheet_id"]: {
            item["evidence_id"]: str(item["text"]) for item in payload["texts"]
        }
        for payload in pages_payload
    }
    fields_by_page: Dict[str, Dict[str, Dict[str, Any]]] = defaultdict(dict)
    audit = {"accepted": 0, "rejected_not_verbatim": 0, "unknown": 0, "malformed": 0}
    for proposal in (decoded or {}).get("proposals") or []:
        raw_field = str(proposal.get("field") or "")
        if "|" not in raw_field:
            audit["malformed"] += 1
            continue
        sheet_id, fieldname = raw_field.rsplit("|", 1)
        if sheet_id not in texts_by_page or fieldname not in LLM_TARGET_FIELDS:
            audit["malformed"] += 1
            continue
        value = proposal.get("value")
        if not isinstance(value, Mapping) or "value" not in value:
            audit["unknown"] += 1
            continue
        candidate = str(value.get("value") or "").strip()
        refs = [str(ref) for ref in proposal.get("evidence_refs") or []]
        cited = [texts_by_page[sheet_id].get(ref, "").strip() for ref in refs]
        if not candidate or candidate not in cited:
            audit["rejected_not_verbatim"] += 1
            continue
        fields_by_page[sheet_id][fieldname] = {
            "value": candidate,
            "basis": "llm_organized",
            "evidence_refs": refs,
        }
        audit["accepted"] += 1
    return {"fields_by_page": dict(fields_by_page), "audit": audit}


def organize_fields_with_llm(
    pages_payload: Sequence[Mapping[str, Any]],
    *,
    workspace: Optional[Union[str, Path]] = None,
    batch_size: int = 6,
    max_calls: int = 4,
) -> Dict[str, Any]:
    """按预算分批调用 LLM 做字段归位；返回逐页字段 + 调用/防伪审计。"""

    from cdm_ir.llm import LLMProvider, LLMProviderError
    from cdm_ir.llm.proposals import (
        SEMANTIC_PROPOSAL_OUTPUT_SCHEMA,
        decode_semantic_proposal,
    )

    provider = LLMProvider() if workspace is None else LLMProvider(workspace=workspace)
    fields_by_page: Dict[str, Dict[str, Dict[str, Any]]] = {}
    audits: List[Dict[str, Any]] = []
    calls = 0
    errors: List[str] = []
    for start in range(0, len(pages_payload), batch_size):
        if calls >= max_calls:
            break
        batch = list(pages_payload[start : start + batch_size])
        prompt = build_llm_prompt(batch)
        calls += 1
        try:
            response = provider.complete(
                prompt, output_schema=SEMANTIC_PROPOSAL_OUTPUT_SCHEMA
            )
        except LLMProviderError as error:
            errors.append(str(error)[:400])
            continue
        validated = validate_llm_fields(decode_semantic_proposal(response.data), batch)
        audits.append(validated["audit"])
        for sheet_id, fields in validated["fields_by_page"].items():
            fields_by_page.setdefault(sheet_id, {}).update(fields)
    return {
        "fields_by_page": fields_by_page,
        "llm_calls": calls,
        "audits": audits,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# 阶梯总控
# ---------------------------------------------------------------------------


def _run_single_page_fallback(
    pages: Sequence[PageEntities],
    *,
    profiles: Sequence[DialectProfile],
    directory_numbers: Sequence[str],
    region_by_page: Dict[str, List[float]],
    fields_by_page: Dict[str, Dict[str, Dict[str, Any]]],
) -> Dict[str, Any]:
    """第三级：逐页定图签区，页内跑 profile 竞争。返回 level3 报告。"""

    winners: Dict[str, Optional[str]] = {}
    scores: Dict[str, Dict[str, Any]] = {}
    for page in pages:
        region = detect_title_region_single_page(page)
        if region is None:
            continue
        region_by_page[page.sheet_id] = list(region)
        label_texts = [e for e in page.entities if e.get("is_text")]
        competition = compete_profiles(
            profiles,
            pages=[page],
            label_entities=label_texts,
            region=region,
            directory_numbers=directory_numbers,
        )
        winners[page.sheet_id] = competition["winner"]
        scores[page.sheet_id] = competition["scores"]
        if competition["winner"] is None:
            continue
        paired = competition["fields_by_page"].get(page.sheet_id) or {}
        for item in paired.values():
            item["state"] = EVIDENCE_FEATURE
        fields_by_page[page.sheet_id] = paired
    return {
        "used": True,
        "regions": {k: v for k, v in region_by_page.items()},
        "profile_winners": winners,
        "profile_scores": scores,
    }


def run_ladder(
    pages: Sequence[PageEntities],
    *,
    directory_numbers: Sequence[str] = (),
    use_llm: bool = False,
    llm_max_calls: int = 4,
    llm_workspace: Optional[Union[str, Path]] = None,
    profiles: Sequence[DialectProfile] = DIALECT_PROFILES,
) -> Dict[str, Any]:
    """对一组页面跑阶梯 2→3→4，返回逐页字段与全过程审计。

    - ≥3 页：第二级跨页结构交集（模板/内容分离 + profile 竞争 + 目录定标）。
    - <3 页：第三级单页形状指纹兜底（页内 profile 竞争）。
    - use_llm=True 时对区域文字追加第四级 LLM 归位（只补确定性未解字段，
      并对 drawing_number/title/scale 做盲读交叉核对）。

    字段配对由 ``profiles``（院方言标定档案）平权竞争决定：逐 profile
    确定性配对、按证据打分，取最高且过门槛者；无人过门槛则诚实留空，
    交由第四级（若启用）兜底。
    """

    report: Dict[str, Any] = {"task": LADDER_TASK, "pages": {}, "levels": {}}
    region_by_page: Dict[str, List[float]] = {}
    fields_by_page: Dict[str, Dict[str, Dict[str, Any]]] = {p.sheet_id: {} for p in pages}

    if len(pages) >= MIN_PAGES_FOR_INTERSECTION:
        intersection = cross_sheet_intersection(pages)
        region = detect_title_region_cross_sheet(intersection, pages)
        slots: List[Dict[str, Any]] = []
        competition: Dict[str, Any] = {"winner": None, "scores": {}}
        if region is not None:
            reference = pages[0]
            competition = compete_profiles(
                profiles,
                pages=pages,
                label_entities=intersection["pages"][reference.sheet_id]["template"],
                region=region,
                directory_numbers=directory_numbers,
            )
            slots = competition["slots"]
            for page in pages:
                region_by_page[page.sheet_id] = list(region)
                paired = competition["fields_by_page"].get(page.sheet_id) or {}
                for item in paired.values():
                    item["state"] = EVIDENCE_CROSS_SHEET
                fields_by_page[page.sheet_id] = paired
        report["levels"]["level2_cross_sheet"] = {
            "used": True,
            "stats": intersection["stats"],
            "region_rel_bbox": region,
            "profile_winner": competition["winner"],
            "profile_scores": competition["scores"],
            "field_slots": [
                {"field": s["field"], "label_text": s["label_text"], "label_rel_bbox": s["label_rel_bbox"]}
                for s in slots
            ],
            "field_slot_count": len(slots),
        }
        if region is None:
            report["levels"]["level3_single_page"] = {
                **_run_single_page_fallback(
                    pages,
                    profiles=profiles,
                    directory_numbers=directory_numbers,
                    region_by_page=region_by_page,
                    fields_by_page=fields_by_page,
                ),
                "fallback_from_level2": True,
            }
    else:
        report["levels"]["level2_cross_sheet"] = {
            "used": False,
            "reason": f"page_count={len(pages)} < {MIN_PAGES_FOR_INTERSECTION}",
        }
        report["levels"]["level3_single_page"] = _run_single_page_fallback(
            pages,
            profiles=profiles,
            directory_numbers=directory_numbers,
            region_by_page=region_by_page,
            fields_by_page=fields_by_page,
        )

    # 目录定标校验：解出的图号必须命中图纸目录才算 evidenced
    directory_set = {
        normalize_drawing_number(n) for n in directory_numbers if str(n).strip()
    }
    calibration = {"directory_numbers": sorted(directory_set), "hits": 0, "misses": []}
    if directory_set:
        for page in pages:
            item = fields_by_page[page.sheet_id].get("drawing_number")
            if item is None:
                continue
            if normalize_drawing_number(item["value"]) in directory_set:
                calibration["hits"] += 1
            else:
                item["state"] = "recovered_not_in_directory"
                calibration["misses"].append(
                    {"sheet_id": page.sheet_id, "value": item["value"]}
                )
    report["calibration"] = calibration

    # 第四级：LLM 归位
    llm_report: Dict[str, Any] = {"used": False}
    if use_llm and region_by_page:
        payloads = []
        for page in pages:
            region = region_by_page.get(page.sheet_id)
            if region is None:
                continue
            region_texts = [
                e for e in page.entities if e.get("is_text") and _in_region(e, region)
            ]
            payloads.append(format_region_texts_for_llm(page, region_texts))
        llm_result = organize_fields_with_llm(
            payloads,
            workspace=llm_workspace,
            max_calls=llm_max_calls,
        )
        agreement = {"compared": 0, "agree": 0, "disagreements": []}
        for sheet_id, llm_fields in llm_result["fields_by_page"].items():
            for fieldname, item in llm_fields.items():
                deterministic = fields_by_page.get(sheet_id, {}).get(fieldname)
                if deterministic is None:
                    entry = dict(item)
                    entry["state"] = EVIDENCE_LLM
                    fields_by_page.setdefault(sheet_id, {})[fieldname] = entry
                else:
                    agreement["compared"] += 1
                    if deterministic["value"] == item["value"]:
                        agreement["agree"] += 1
                    else:
                        agreement["disagreements"].append(
                            {
                                "sheet_id": sheet_id,
                                "field": fieldname,
                                "deterministic": deterministic["value"],
                                "llm": item["value"],
                            }
                        )
        llm_report = {
            "used": True,
            "llm_calls": llm_result["llm_calls"],
            "anti_forgery_audits": llm_result["audits"],
            "errors": llm_result["errors"],
            "cross_check_agreement": agreement,
        }
    report["levels"]["level4_llm"] = llm_report

    report["pages"] = {
        page.sheet_id: {
            "drawing_number_ref": page.drawing_number,
            "region_rel_bbox": region_by_page.get(page.sheet_id),
            "fields": fields_by_page[page.sheet_id],
        }
        for page in pages
    }
    return report


# ---------------------------------------------------------------------------
# builder.py 接入点：第一级缺字段时的降级补齐
# ---------------------------------------------------------------------------


def recover_missing_title_fields(
    *,
    sheet_packages_dir: Union[str, Path],
    texts_source: Union[str, Path],
    directory_numbers: Sequence[str] = (),
    use_llm: bool = False,
) -> Dict[str, Any]:
    """从内容包目录跑阶梯，返回 handle → {field: value} 供 builder 补缺字段。

    键为图签 INSERT 所在 sheet 的 handle token（sheet_id 冒号后段），
    builder 侧按 insert_handle 对齐。
    """

    packages_dir = Path(sheet_packages_dir)
    texts_by_handle = load_texts_by_handle(texts_source)
    pages: List[PageEntities] = []
    for package_path in sorted(packages_dir.glob("sheet-package-*.json")):
        with package_path.open("r", encoding="utf-8") as handle:
            package = json.load(handle)
        page = load_page(package, texts_by_handle)
        if page is not None:
            pages.append(page)
    if not pages:
        return {"fields_by_handle": {}, "report": {"error": "no_sheet_packages"}}
    report = run_ladder(
        pages,
        directory_numbers=directory_numbers,
        use_llm=use_llm,
    )
    fields_by_handle: Dict[str, Dict[str, Any]] = {}
    for sheet_id, page_report in report["pages"].items():
        token = sheet_id.rsplit(":", 1)[-1]
        fields_by_handle[token] = {
            fieldname: item for fieldname, item in page_report["fields"].items()
        }
    return {"fields_by_handle": fields_by_handle, "report": report}


_CORE_TITLE_FIELDS = ("drawing_number", "title", "scale")
_TITLE_BLOCK_PATCH_FIELDS = tuple(dict.fromkeys(FIELD_LABELS.values()))


def _patch_fields_for(object_type: str) -> Tuple[str, ...]:
    if object_type == "TitleBlock":
        return _TITLE_BLOCK_PATCH_FIELDS
    if object_type == "Sheet":
        return _CORE_TITLE_FIELDS
    return ()


def apply_ladder_to_documents(
    *,
    documents_dir: Union[str, Path],
    sheet_packages_dir: Union[str, Path],
    texts_source: Union[str, Path],
    use_llm: bool = False,
) -> Dict[str, Any]:
    """切页之后补第一级图签空缺：只填空字段，不覆盖直读值。

    Sheet 只补图号/图名/比例。TitleBlock 另外补词表里的扩展字段
    （工程名称、建设单位、设计/校对等）；核心三项已有值时仍会跑阶梯，
    把本图属性块从未携带的字段写进去。
    """

    documents_path = Path(documents_dir).expanduser().resolve()
    documents_file = documents_path / "documents.jsonl"
    summary: Dict[str, Any] = {
        "status": "skipped",
        "missing_field_count": 0,
        "recovered_fields": [],
        "rewrote_documents": False,
    }
    if not documents_file.is_file():
        summary["status"] = "documents_missing"
        return summary
    texts_path = Path(texts_source).expanduser().resolve()
    if not texts_path.is_file():
        summary["status"] = "texts_source_missing"
        return summary

    records = list(_read_jsonl(documents_file))
    directory_numbers = [
        str(record.get("drawing_number") or "")
        for record in records
        if record.get("object_type") == "DeclaredSheet"
        and record.get("drawing_number")
    ]
    missing: List[Tuple[str, str, str]] = []
    for record in records:
        object_type = record.get("object_type")
        if object_type not in {"Sheet", "TitleBlock"}:
            continue
        token = _document_handle_token(record)
        if not token:
            continue
        for fieldname in _patch_fields_for(str(object_type)):
            if not str(record.get(fieldname) or "").strip():
                missing.append((token, object_type, fieldname))
            elif (record.get("recovered_title_fields") or {}).get(fieldname):
                # 已由本阶梯回填的空位仍计入 missing，重跑与首跑盘存一致。
                missing.append((token, object_type, fieldname))
    summary["missing_field_count"] = len(missing)
    if not missing:
        summary["status"] = "not_needed"
        _write_ladder_into_manifest(documents_path, summary)
        return summary

    recovery = recover_missing_title_fields(
        sheet_packages_dir=sheet_packages_dir,
        texts_source=texts_path,
        directory_numbers=directory_numbers,
        use_llm=use_llm,
    )
    fields_by_handle = recovery.get("fields_by_handle") or {}
    recovered: List[Dict[str, Any]] = []
    for record in records:
        object_type = record.get("object_type")
        if object_type not in {"Sheet", "TitleBlock"}:
            continue
        token = _document_handle_token(record)
        recovered_fields = fields_by_handle.get(token) or {}
        provenance = dict(record.get("recovered_title_fields") or {})
        for fieldname in _patch_fields_for(str(object_type)):
            existing = str(record.get(fieldname) or "").strip()
            previous_recovery = provenance.get(fieldname)
            if existing and not previous_recovery:
                continue
            item = recovered_fields.get(fieldname) or {}
            value = str(item.get("value") or "").strip()
            if not value or item.get("state") == "recovered_not_in_directory":
                continue
            record[fieldname] = value
            provenance[fieldname] = {
                "value": value,
                "state": item.get("state"),
            }
            recovered.append(
                {
                    "handle": token,
                    "object_type": object_type,
                    "field": fieldname,
                    "value": value,
                    "state": item.get("state"),
                }
            )
        if provenance:
            record["recovered_title_fields"] = provenance
    summary["recovered_fields"] = recovered
    summary["recovered_field_count"] = len(recovered)
    summary["recovered_field_names"] = sorted({item["field"] for item in recovered})
    report = recovery.get("report") or {}
    calibration = report.get("calibration") or {}
    level2 = (report.get("levels") or {}).get("level2_cross_sheet") or {}
    level3 = (report.get("levels") or {}).get("level3_single_page") or {}
    summary["directory_calibration_hits"] = calibration.get("hits")
    summary["level2_field_slot_count"] = level2.get("field_slot_count")
    summary["profile_competition"] = {
        "level2_winner": level2.get("profile_winner"),
        "level2_scores": level2.get("profile_scores"),
        "level3_winners": level3.get("profile_winners"),
    }
    summary["status"] = "recovered" if recovered else "no_recovery"
    if recovered:
        _write_jsonl(documents_file, records)
        summary["rewrote_documents"] = True
    _write_ladder_into_manifest(documents_path, summary)
    return summary


def _document_handle_token(record: Mapping[str, Any]) -> str:
    if record.get("object_type") == "Sheet":
        return str(record.get("sheet_id") or "").rsplit(":", 1)[-1]
    insert_ref = record.get("insert_ref") or {}
    handle = str(insert_ref.get("handle") or "")
    if handle:
        return handle
    return str(record.get("title_block_id") or "").rsplit(":", 1)[-1]


def _write_ladder_into_manifest(
    documents_path: Path, summary: Mapping[str, Any]
) -> None:
    manifest_path = documents_path / "manifest.json"
    if not manifest_path.is_file():
        return
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    manifest["title_block_ladder"] = dict(summary)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


from cdm_ir.core.io import (  # noqa: E402（IO 收敛到 core）
    iter_jsonl_strict as _read_jsonl,
    write_jsonl as _write_jsonl,
)
