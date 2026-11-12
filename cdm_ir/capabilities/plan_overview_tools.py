"""``review.plan_overview_check``: a plan's 工程概况 claims, each with one verdict against the drawing set.

The plan is read from the inbox (no model, nothing written): the paragraphs of its overview chapters
(titles with 概况 / 概述 / 简介 / 基本情况, or the ``section`` asked for) and the stored transcripts of
their pictures, labelled 图片转写·待核对. The claims they make (storey counts above, below and in
part; storey heights; named levels and the ±0.000 datum; building height; areas; structure and
foundation type; use) are judged against the same reading of the drawings as
``extract.project_skeleton``: the K1 skeleton and the general-notes statements of the evidence index.

Verdicts:

- ``consistent``: the drawings state it, or it follows from what they state (the stated storey count
  with the column plans' level ranges).
- ``basis_undeclared``: the level chain explains the number, but the drawings do not state how it is
  counted (which levels make a storey, which top a storey runs to), or it fits only a local part.
- ``conflict``: the drawings state a different value of the same thing, quoted with its handle, and no
  reading of the level chain reconciles the two. Only text read from the plan itself can conflict.
- ``not_checkable_from_structure``: structural drawings hold no such fact (areas, use).
- ``needs_review``: anything else.

Areas are also summed: parts that do not add up to the stated total are a plan-internal candidate.
``to_record`` merges the claims that need a finding, one entry per topic and verdict; its ``finding``
is in the shape ``review.findings.record`` takes.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator

from cdm_ir.capabilities.drawing_scope import (
    DRAWING_IDS_FIELD,
    DRAWING_IDS_MAX,
    DrawingScope,
    DrawingScopeError,
    ScopedPort,
    catalog_with,
    drawing_ids_property,
    elsewhere_warning,
    resolve_drawing_scope,
    scope_error as drawing_scope_error,
)
from cdm_ir.capabilities.envelope import (
    empty_counts,
    envelope_output_schema,
    host_rendered_bytes,
    wrap_empty,
    wrap_error,
    wrap_ok,
    wrap_truncated,
)
from cdm_ir.capabilities.models import SCOPE_FIELDS, CapabilitySpec
from cdm_ir.capabilities.paging import INLINE_BUDGET, page_policy
from cdm_ir.capabilities.plan_tools import _section_path_of, _section_scope
from cdm_ir.capabilities.review_findings_tools import find_quote, image_places, plan_text_rows, schema_error
from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort
from cdm_ir.capabilities.skeleton_tools import (
    _Words,
    _chains,
    _clip,
    _ends,
    _m,
    _solid,
    _underground_views,
    _value,
    project_set,
)
from cdm_ir.disciplines.structure.extractors.readers import skeleton as sk
from cdm_ir.disciplines.structure.extractors.readers.evidence_index import build_project_evidence
from cdm_ir.plan.image_transcripts import TRANSCRIPT_LABEL
from cdm_ir.plan.images import ELIGIBLE
from cdm_ir.plan.inbox import parse_inbox_document_cached
from cdm_ir.review.evidence_boxes import drawing_catalog

CAPABILITY_ID = "review.plan_overview_check"
CLAIMS_MAX = 40
EVIDENCE_MAX = 6  # review.findings.record takes 1-6 evidence items per finding
HANDLES_MAX = 6
QUOTE_MAX = 200  # review.findings.record plan_anchor.quote
TITLE_MAX = 60
REASON_MAX = 400
TEXT_MAX = 60
SECTION_MAX = 80
NOT_CHECKED_MAX = 8
RESPONSE_BUDGET = INLINE_BUDGET - 2_000  # room for the runtime's own warnings
TOL_M = 0.01
AREA_TOL = 0.01

CONSISTENT = "consistent"
BASIS_UNDECLARED = "basis_undeclared"
CONFLICT = "conflict"
NOT_CHECKABLE = "not_checkable_from_structure"
NEEDS_REVIEW = "needs_review"
VERDICTS = (CONSISTENT, BASIS_UNDECLARED, CONFLICT, NOT_CHECKABLE, NEEDS_REVIEW)
VERDICT_TEXT = {
    CONSISTENT: "一致",
    BASIS_UNDECLARED: "口径未声明",
    CONFLICT: "与图纸冲突",
    NOT_CHECKABLE: "结构图无法核对",
    NEEDS_REVIEW: "需人工核对",
}
_RANK = {CONSISTENT: 0, NOT_CHECKABLE: 1, BASIS_UNDECLARED: 2, NEEDS_REVIEW: 3, CONFLICT: 4}
_CATEGORY = {BASIS_UNDECLARED: "scope_mismatch", NOT_CHECKABLE: "scope_mismatch", CONFLICT: "drawing_conflict"}

INPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["inbox_entry_id", DRAWING_IDS_FIELD],
    "properties": {
        "inbox_entry_id": {
            "type": "string", "minLength": 1, "maxLength": 200,
            "description": "方案的 inbox_entry_id",
        },
        DRAWING_IDS_FIELD: drawing_ids_property(
            f"拿来核对的图，必填，1～{DRAWING_IDS_MAX} 张（写 ui.catalog.sheets 的 drawing_id，标题栏图号也认）："
            "层数、层高、建筑高度看结构设计总说明类图（含地下室总说明）和剖面或各层平面（图名带标高），"
            "结构形式、基础形式看总说明和基础平面；只用这几张图的说法和标高核对，看更多图就分批调用"
        ),
        "section": {
            "type": "string", "minLength": 1, "maxLength": SECTION_MAX,
            "description": "只核对这一章（含下级章节）：章节号如 1.2，或章节标题；缺省读标题含“概况”“概述”“简介”的章节",
        },
    },
}
DATA_PROPERTIES: dict[str, Any] = {
    "inbox_entry_id": {"type": "string"},
    "digest": {"type": "array"},
    "items": {"type": "array"},
    "closure": {"type": "array"},
    "to_record": {"type": "array"},
    "not_checked": {"type": "array"},
    "coverage": {"type": "object"},
    "scope": {"type": "object"},
}
PURPOSE = (
    "逐条核对方案“工程概况”里的声明（只读，不调模型）：读概况类章节的正文、表格和已存图片转写（标“图片转写·待核对”），"
    "抽出层数（地上/地下/局部）、层高与各层标高、±0.000 绝对标高、建筑高度、面积（总面积与地上/地下/主楼/裙房分项）、"
    "结构形式、基础形式、用途；每条对照整套图的标高骨架与总说明原文给结论：consistent（图纸写明且一致）、"
    "basis_undeclared（标高链能解释但图纸没写明计数或口径，或只对应局部）、conflict（图纸写明了不同的值，附图纸原文与 handle）、"
    "not_checkable_from_structure（面积、用途等结构图纸没有对应事实）、needs_review；另做面积算术闭合（分项之和与总面积不符时给方案内部候选）。"
    "每条带方案引文（quote、paragraph_id、section_path）与图纸证据（图号与 handles）；to_record 按主题与结论合并，"
    "每项的 finding 可原样放进 review.findings.record 的 findings。section 只核对一章。"
)
NOT_COMPARED = (
    "只核对层数、层高、标高、建筑高度、面积、结构与基础形式、用途；防水、耐火、装饰装修、单位与工期等不核对。"
    "相邻楼面标高之差不当层高；只用于房间、构件或局部轴线范围的标高不当整层。"
    "图纸的立面、剖面和详图里的标高符号不在骨架里，没读到不等于图纸没有。"
)
NEXT_HINTS = [
    {"tool": "review.findings.record", "why": "把 to_record 每项的 finding 原样放进 findings 记问题"},
    {"tool": "extract.project_skeleton", "why": "要追查某个标高的全部出处或某段高度怎么来时再读"},
    {"tool": "plan.read", "why": "按 section_path 读引文上下文"},
]

_VALIDATOR = Draft202012Validator(INPUT_SCHEMA)
_OVERVIEW_TITLE = re.compile(r"概况|概述|简介|基本情况")
_NUMERAL = r"(?:\d{1,3}|[一二两三四五六七八九十]{1,3})"
_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}

# A clause ends at 。；; or a comma that is not a thousands separator.
_CLAUSE_SPLIT = re.compile(r"[;；。\n]|(?<!\d)[,，]|[,，](?!\d)")
_USE_LABEL = re.compile(r"(?:工程)?(?:主要)?(?:功能或用途|使用功能|建筑功能|建筑用途|用途|建筑类型|建筑类别)")
_LABELS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("count", re.compile(r"(?:建筑)?层数|楼层数")),
    ("height", re.compile(r"(?:标准层|首层|底层|顶层|最大|地下室?|(?:\d{1,2}|[一二三四五六七八九十]{1,3})层)?层高")),
    ("building_height", re.compile(r"(?:建筑物?|房屋|结构)(?:总)?高度|檐口高度")),
    ("area", re.compile(r"[\u4e00-\u9fff]{0,5}?面积")),
    ("foundation", re.compile(r"基础(?:结构)?(?:形式|类型|型式)")),
    ("structure", re.compile(r"(?:主体)?结构(?:形式|类型|体系|型式)")),
    ("use", _USE_LABEL),
    ("other", re.compile(
        r"耐火等级|防水等级|防水材料|防水|装饰装修|抗震设防烈度|抗震等级|设计使用年限|结构安全等级|安全等级|"
        r"工程名称|工程性质|工程地址|建设规模|建设单位|设计单位|勘察单位|监理单位|总承包单位|施工单位|"
        r"质量监督单位|合同要求|项目承包范围|主要分包工程|工期"
    )),
)
_LABEL_ORDER = {kind: position for position, (kind, _pattern) in enumerate(_LABELS)}
_COUNT_TOKEN = re.compile(
    r"(?P<mark>地上|地下室?|裙楼|裙房|主楼|塔楼)"
    rf"|(?P<local>局部[\u4e00-\u9fff]{{0,8}}?)?(?P<n>{_NUMERAL})\s*层(?![高面顶底板梁柱数])"
)
_STOREY_NAMES = (
    rf"首层|底层|标准层|顶层|地下室?(?:{_NUMERAL}层)?"
    rf"|{_NUMERAL}(?:\s*[/、~～-]\s*{_NUMERAL})*\s*层"
)
_HEIGHT_TOKEN = re.compile(
    rf"(?P<names>{_STOREY_NAMES})"
    r"|(?P<values>\d+(?:\.\d+)?(?:\s*/\s*\d+(?:\.\d+)?)*)\s*(?:米|m)(?![²2a-zA-Z\d])"
)
_HEIGHT_HINT = re.compile(r"层高")
_LENGTH = re.compile(r"(\d+(?:\.\d+)?)\s*(?:米|m)(?![²2a-zA-Z\d])")
_AREA_VALUE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:m2|m²|㎡|平方米|平米)")
_EMPTY_VALUE = re.compile(r"^[\s/\-—－无]*$")
_DATUM = re.compile(
    r"±\s*0\.0+\s*(?:相当于|对应|为)[^0-9+\-]{0,12}?([+\-]?\d+\.\d+)\s*(?:m|米)?"
)
_LEVEL_CLAIM = re.compile(
    rf"(主屋面|屋面|檐口|女儿墙|顶板|首层|底层|{_NUMERAL}层)(?:结构)?(?:楼面|板面|地面)?标高\s*(?:为|是|:|：)?\s*([+\-]?\d+\.\d{{2,3}})"
)
_USE_TOKEN = re.compile(r"[\u4e00-\u9fffA-Za-z0-9()（）]+")
_BOOK_TITLE = re.compile(r"《[^》]*》|<<[^>]*>>")
_CONDITIONAL = re.compile(r"当|如|若|如果")

_STRUCTURE_WORDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("框架-剪力墙", re.compile(r"框架\s*[-—－–]?\s*剪力墙|框剪")),
    ("框架-核心筒", re.compile(r"框架\s*[-—－–]?\s*核心筒")),
    ("剪力墙", re.compile(r"剪力墙")),
    ("排架", re.compile(r"排架")),
    ("门式刚架", re.compile(r"门式[刚钢]架")),
    ("钢结构", re.compile(r"钢结构|钢框架")),
    ("砌体", re.compile(r"砌体结构|砖混|混合结构")),
    ("框架", re.compile(r"框架")),
)
_STRUCTURE_CLAUSE = re.compile(r"(?:框架\s*[-—－–]?\s*(?:剪力墙|核心筒)|框剪|剪力墙|排架|门式[刚钢]架|钢框架|框架|砌体|砖混|混合)结构|钢结构")
_STRUCTURE_STATED = (
    re.compile(r"结构(?:类型|形式|体系|型式)\s*(?:为|是|采用|:|：)\s*([^,，;；。]{1,16})"),
    re.compile(r"本(?:工程|项目)[^,，;；。]{0,10}?(?:采用|为)\s*([^,，;；。]{1,12}?结构)"),
)
_FOUNDATION_WORDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("独立基础", re.compile(r"独立(?:柱)?基础|独基|坡形基础|阶形基础|杯[形口]基础")),
    ("条形基础", re.compile(r"条形基础|条基")),
    ("筏形基础", re.compile(r"筏形基础|筏板基础|筏板|筏基|满堂基础")),
    ("桩基础", re.compile(r"桩基础|桩基|(?:管|灌注|预制|方|钻孔)桩")),
    ("箱形基础", re.compile(r"箱形基础|箱基")),
)
_FOUNDATION_CLAUSE = re.compile(r"基础\s*(?:采用|为|形式|类型)|采用[^,，;；。]{0,8}基础")
_FOUNDATION_STATED = (
    re.compile(r"本(?:工程|项目)[^,，;；。]{0,8}?(?:采用|为)\s*([^,，;；。]{0,10}?基础)"),
    re.compile(r"基础(?:形式|类型|型式)\s*(?:为|是|采用|:|：)\s*([^,，;；。]{1,16})"),
)
_LOCAL_PLACE = re.compile(r"水池|局部|地下室|电梯井|集水坑|设备")
_USE_STATED = (
    re.compile(r"(?:使用功能|建筑功能|建筑用途|用途)\s*(?:为|是|:|：)\s*([\u4e00-\u9fff]{2,10})"),
    re.compile(
        r"本(?:工程|建筑|项目)(?:为|是)\s*([\u4e00-\u9fff]{0,8}?(?:车间|厂房|仓库|库房|住宅|宿舍|办公楼|综合楼|教学楼|医院|商场|酒店|食堂))"
    ),
)
# Words in drawing texts that point at a use without stating it; "牛腿" alone also serves lifts.
_USE_SIGNAL = re.compile(r"吊车|行车|车档|车挡|厂廊|厂房|车间|仓库|库房|住宅|宿舍|教室|病房|办公室")
_INDUSTRIAL = re.compile(r"吊车|行车|车档|车挡|厂廊|厂房|车间|仓库|库房|仓储|生产|工业")
_AREA_TEXT = re.compile(r"建筑面积")

_TOPIC_ORDER = ("层数", "层高", "地下", "标高", "建筑高度", "面积", "结构形式", "基础形式", "用途")
_OTHER_GROUPS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("防水", re.compile(r"防水"), "防水等级与材料不在本工具范围；按部位用 review.drawing_evidence_for_plan 查图纸的防水要求"),
    ("抗震与安全等级", re.compile(r"抗震|使用年限|安全等级"), "用 review.drawing_evidence_for_plan 查结构总说明"),
    ("耐火等级、装饰装修", re.compile(r"耐火|装饰"), "建筑专业内容，结构图纸不涉及，不作为对图问题"),
    ("名称、单位、造价、工期等", re.compile(r"."), "不是图纸事实；“某工程”等占位名称由 plan.consistency_scan 查"),
)


def plan_overview_check_spec() -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=CAPABILITY_ID,
        version="1.0.0",
        category="deterministic_compute",
        discipline="common",
        purpose=PURPOSE,
        input_schema=INPUT_SCHEMA,
        output_schema=envelope_output_schema(DATA_PROPERTIES),
        scopes=tuple(sorted(SCOPE_FIELDS)),
        prerequisites=(),
        consumes=("inbox_reference", "catalog_source"),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("inbox_reference", "capability", "schema"),
        failure_modes=("invalid_input", "not_found", "precondition_missing"),
        evidence_requirements=("permission_header", "scope", "catalog_source"),
        derivation_outputs=("none",),
        result_size_policy=page_policy(CLAIMS_MAX),
    )


# --------------------------------------------------------------------------- numbers and words


def _count_number(text: str) -> int | None:
    text = text.strip()
    if text.isdigit():
        return int(text)
    if not text or any(char not in _CN_DIGITS and char != "十" for char in text):
        return None
    if "十" not in text:
        return _CN_DIGITS[text] if len(text) == 1 else None
    tens, _sep, ones = text.partition("十")
    return (_CN_DIGITS.get(tens, 0) if tens else 1) * 10 + (_CN_DIGITS.get(ones, 0) if ones else 0)


def _num(value: float) -> str:
    text = f"{value:.3f}".rstrip("0").rstrip(".")
    return text or "0"


def _area(value: float) -> str:
    return f"{value:.2f}"


def _words_of(text: str, table: Sequence[tuple[str, re.Pattern[str]]]) -> tuple[str, ...]:
    """The canonical words of ``table`` in ``text``; a matched span is consumed so 框架-剪力墙 is not also 框架."""

    found: list[str] = []
    rest = text
    for name, pattern in table:
        if pattern.search(rest):
            found.append(name)
            rest = pattern.sub(" ", rest)
    return tuple(found)


def _main_and_local(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Foundation types of a plan clause: those after 局部 (within a few characters) are local."""

    main: list[str] = []
    local: list[str] = []
    for name, pattern in _FOUNDATION_WORDS:
        for match in pattern.finditer(text):
            before = text[max(0, match.start() - 8):match.start()]
            target = local if "局部" in before else main
            if name not in target:
                target.append(name)
    return tuple(main), tuple(local)


def _plain(text: str) -> str:
    return _BOOK_TITLE.sub("", str(text or ""))


# --------------------------------------------------------------------------- the plan's claims


@dataclass(frozen=True)
class _Source:
    """Where a claim is written: a paragraph, or a picture's transcript after a paragraph."""

    paragraph_id: str | None
    section_path: str
    section: str
    text: str  # the paragraph text, or the transcript line
    transcript: bool = False
    image: str | None = None  # where the picture sits ("1.3 节第 1 张图片")


@dataclass(frozen=True)
class _Claim:
    kind: str  # count / height / level / datum / building_height / area / structure / foundation / use
    topic: str
    label: str  # the claim in words ("局部 6 层", "三层层高 7.2 m")
    quote: str  # verbatim plan text holding the claim (a transcript line when ``source.transcript``)
    source: _Source
    part: str = ""
    value: float | None = None
    storey: int | str | None = None
    local: str | None = None  # 局部…: the words between 局部 and the number
    words: tuple[str, ...] = ()
    local_words: tuple[str, ...] = ()
    text: str = ""  # the claimed value as written (use)


@dataclass
class _Reading:
    claims: list[_Claim]
    other_labels: list[tuple[str, _Source]]


def _segments(clause: str) -> list[tuple[str, int, int, int]]:
    """(kind, label start, label end, segment end) of the labelled fields in ``clause``, in order."""

    found: list[tuple[int, int, str]] = []
    for kind, pattern in _LABELS:
        for match in pattern.finditer(clause):
            found.append((match.start(), match.end(), kind))
    found.sort(key=lambda item: (item[0], -(item[1] - item[0]), _LABEL_ORDER[item[2]]))
    kept: list[tuple[int, int, str]] = []
    for start, end, kind in found:
        if kept and start < kept[-1][1]:
            continue
        kept.append((start, end, kind))
    return [
        (kind, start, end, kept[position + 1][0] if position + 1 < len(kept) else len(clause))
        for position, (start, end, kind) in enumerate(kept)
    ]


class _Reader:
    """Claims of one paragraph (or transcript line) and the fields it carries that are not checked."""

    def __init__(self, source: _Source) -> None:
        self.source = source
        self.claims: list[_Claim] = []
        self.other: list[str] = []
        self.count_part = ""
        self.last_kind = ""

    def read(self) -> None:
        text = self.source.text
        start = 0
        for match in [*_CLAUSE_SPLIT.finditer(text), None]:
            end = match.start() if match is not None else len(text)
            clause = text[start:end]
            if clause.strip():
                self._clause(clause)
            if match is not None:
                start = match.end()

    def _claim(self, kind: str, topic: str, label: str, quote: str, **fields: Any) -> None:
        self.claims.append(_Claim(kind=kind, topic=topic, label=label, quote=_quote(quote), source=self.source, **fields))

    def _clause(self, clause: str) -> None:
        segments = _segments(clause)
        head_end = segments[0][1] if segments else len(clause)
        head = clause[:head_end]
        if head.strip():
            self._unlabelled(head, clause)
        for kind, label_start, label_end, end in segments:
            label = clause[label_start:label_end]
            body = clause[label_end:end]
            quote = clause[label_start:end].strip()
            if kind == "count":
                self._counts(body, quote, inherit=False)
            elif kind == "height":
                self._heights(body, quote, label=label)
            elif kind == "building_height":
                self._building_height(body, quote, label)
            elif kind == "area":
                self._area(body, quote, label)
            elif kind == "structure":
                self._structure(body, quote, label)
            elif kind == "foundation":
                self._foundation(body, quote, label)
            elif kind == "use":
                self._use(body, quote, label)
            else:
                self.other.append(label)
            self.last_kind = kind

    def _unlabelled(self, head: str, clause: str) -> None:
        quote = head.strip()
        if _COUNT_TOKEN.search(head) and not _LENGTH.search(head):
            before = len(self.claims)
            self._counts(head, quote, inherit=True)
            if len(self.claims) > before:
                self.last_kind = "count"
        if self.last_kind == "height" or _HEIGHT_HINT.search(head):
            if _LENGTH.search(head):
                self._heights(head, quote, label="")
        if _STRUCTURE_CLAUSE.search(head):
            self._structure(head, quote, "")
        if _FOUNDATION_CLAUSE.search(head) or (self.last_kind == "foundation" and head.lstrip().startswith("局部")):
            self._foundation(head, quote, "")
        for match in _DATUM.finditer(head):
            self._claim("datum", "标高", f"±0.000 相当于绝对标高 {match.group(1)} m", quote, value=float(match.group(1)))
        for match in _LEVEL_CLAIM.finditer(head):
            self._claim(
                "level", "标高", f"{match.group(1)}标高 {match.group(2)}", quote,
                part=match.group(1), value=float(match.group(2)),
            )

    def _counts(self, body: str, quote: str, *, inherit: bool) -> None:
        """Storey counts; outside a 层数 field a number counts only after 地上/地下… or a count before
        it in the same paragraph (so "分2层浇筑" is no claim)."""

        part = self.count_part if inherit else ""
        marked = not inherit or bool(self.count_part)
        found = False
        for match in _COUNT_TOKEN.finditer(body):
            if match.group("mark"):
                part = "地下" if match.group("mark").startswith("地下") else match.group("mark")
                marked = True
                continue
            number = _count_number(match.group("n"))
            if number is None or not marked:
                continue
            local = match.group("local")
            local_words = local[2:] if local else None
            where = part or "地上"
            if local is not None:
                label = f"{'地下' if where == '地下' else ''}局部{local_words or ''} {number} 层"
            else:
                label = f"{where} {number} 层"
            topic = "地下" if where == "地下" else "层数"
            self._claim("count", topic, label, quote, part=where, value=float(number), local=local_words)
            found = True
        if found or not inherit:
            self.count_part = part or self.count_part

    def _heights(self, body: str, quote: str, *, label: str) -> None:
        default = _label_storey(label)
        if default is None and "均" in body:
            default = "all"
        pending: list[int | str] = []
        names: list[str] = []
        for match in _HEIGHT_TOKEN.finditer(body):
            if match.group("names"):
                pending, names = _storeys_of(match.group("names"))
                continue
            values = [float(item) for item in re.split(r"\s*/\s*", match.group("values"))]
            storeys = pending or ([default] if default is not None else ["all"])
            shown = names or [_storey_word(storey) for storey in storeys]
            if len(storeys) == 1 and len(values) > 1:
                values = values[:1]
            if len(values) == 1 and len(storeys) > 1:
                values = values * len(storeys)
            for storey, name, value in zip(storeys, shown, values):
                topic = "地下" if storey == "basement" else "层高"
                self._claim("height", topic, f"{name}层高 {_num(value)} m", quote, storey=storey, value=value)
            pending, names = [], []

    def _building_height(self, body: str, quote: str, label: str) -> None:
        match = _LENGTH.search(body)
        if match:
            value = float(match.group(1))
            self._claim("building_height", "建筑高度", f"{label} {_num(value)} m", quote, value=value)

    def _area(self, body: str, quote: str, label: str) -> None:
        match = _AREA_VALUE.search(body)
        if match is None:
            return
        value = float(match.group(1).replace(",", ""))
        part = _area_part(label)
        self._claim("area", "面积", f"{label} {_area(value)} m²", quote, part=part, value=value)

    def _structure(self, body: str, quote: str, label: str) -> None:
        words = _words_of(body, _STRUCTURE_WORDS)
        if words:
            shown = label or "结构形式"
            self._claim("structure", "结构形式", f"{shown}“{'、'.join(words)}”", quote, words=words, text=body.strip())

    def _foundation(self, body: str, quote: str, label: str) -> None:
        main, local = _main_and_local(body)
        if main or local:
            written = "、".join(main) + (f"（局部{'、'.join(local)}）" if local else "")
            self._claim(
                "foundation", "基础形式", f"{label or '基础形式'}“{written}”", quote,
                words=main, local_words=local, text=body.strip(),
            )

    def _use(self, body: str, quote: str, label: str) -> None:
        tokens = [token for token in _USE_TOKEN.findall(body) if not _USE_LABEL.fullmatch(token)]
        tokens = list(dict.fromkeys(tokens))
        if not tokens or _EMPTY_VALUE.match("".join(tokens)):
            return
        value = "、".join(tokens[:3])
        self._claim("use", "用途", f"{label}“{value}”", quote, text=value)


def _quote(text: str) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= QUOTE_MAX else text[:QUOTE_MAX]


def _label_storey(label: str) -> int | str | None:
    prefix = label[:-2] if label.endswith("层高") else ""
    if not prefix:
        return None
    if prefix == "最大":
        return "max"
    storeys, _names = _storeys_of(prefix)
    return storeys[0] if storeys else None


def _storeys_of(text: str) -> tuple[list[int | str], list[str]]:
    """Storeys a name token covers ("二/三层" → [2, 3]) and their names as written."""

    text = text.replace(" ", "")
    if text in ("首层", "底层"):
        return [1], [text]
    if text.startswith("地下"):
        return ["basement"], ["地下"]
    if text == "标准层":
        return ["standard"], [text]
    if text == "顶层":
        return ["top"], [text]
    stem = text[:-1] if text.endswith("层") else text
    parts = [part for part in re.split(r"[/、~～-]", stem) if part]
    storeys: list[int | str] = []
    names: list[str] = []
    for part in parts:
        number = _count_number(part)
        if number is not None:
            storeys.append(number)
            names.append(f"{part}层")
    return storeys, names


def _storey_word(storey: int | str) -> str:
    return {"max": "最大", "all": "各层", "basement": "地下", "standard": "标准层", "top": "顶层"}.get(
        str(storey), f"第 {storey} 层" if isinstance(storey, int) else str(storey),
    )


def _area_part(label: str) -> str:
    for word, part in (("占地", "占地"), ("基底", "占地"), ("地下", "地下"), ("地上", "地上"), ("主楼", "主楼"),
                       ("塔楼", "主楼"), ("裙", "裙房"), ("总", "总")):
        if word in label:
            return part
    return "总" if label.endswith("建筑面积") and len(label) <= 6 else "其他"


def _read_plan(parsed: Any, paths: set[str], image_reads: Any | None) -> tuple[_Reading, dict[str, Any]]:
    rows = plan_text_rows(parsed)
    claims: list[_Claim] = []
    other: list[tuple[str, _Source]] = []
    read = 0
    for paragraph, _body, label in rows:
        path = str(paragraph.section_path or "")
        if path not in paths:
            continue
        read += 1
        source = _Source(paragraph.paragraph_id, path, label, str(paragraph.text or ""))
        reader = _Reader(source)
        reader.read()
        claims.extend(reader.claims)
        other.extend((word, source) for word in reader.other)
    images = _read_transcripts(parsed, paths, image_reads, rows)
    seen = {(claim.kind, claim.part, claim.storey, claim.value, claim.words) for claim in claims}
    for claim in images.pop("claims"):
        key = (claim.kind, claim.part, claim.storey, claim.value, claim.words)
        if key not in seen:
            seen.add(key)
            claims.append(claim)
    coverage = {"paragraphs_read": read, "images": images}
    return _Reading(claims, other), coverage


def _read_transcripts(parsed: Any, paths: set[str], image_reads: Any | None, rows: Sequence[Any]) -> dict[str, Any]:
    anchors = [
        anchor for anchor in getattr(parsed, "image_anchors", None) or ()
        if str(anchor.section_path or "") in paths and anchor.status == ELIGIBLE
    ]
    unique = list({anchor.sha256: anchor for anchor in anchors}.values())
    block: dict[str, Any] = {"in_sections": len(unique), "transcribed": 0, "claims": []}
    if not unique:
        return block
    switch = "assist_not_wired" if image_reads is None else image_reads.switch()
    if switch is not None:
        block["transcripts_shown"] = False
        return block
    places = image_places(parsed)
    labels = {row[0].paragraph_id: row[2] for row in rows}
    claims: list[_Claim] = []
    for anchor in unique:
        stored = image_reads.transcript(anchor.sha256)
        if stored is None:
            continue
        block["transcribed"] += 1
        lines = [" ".join(cell for cell in row if cell) for row in stored.rows if any(row)]
        lines.extend(line for line in stored.free_text if line)
        after = anchor.after_paragraph_id or None
        for line in lines:
            source = _Source(
                after, str(anchor.section_path or ""), labels.get(after, str(anchor.section_path or "")), line,
                transcript=True, image=places.get(anchor.image_id),
            )
            reader = _Reader(source)
            reader.read()
            claims.extend(reader.claims)
    block["not_transcribed"] = len(unique) - block["transcribed"]
    block["claims"] = claims
    return block


# --------------------------------------------------------------------------- the drawings' facts


@dataclass(frozen=True)
class _Tier:
    lower: float
    upper: float
    drawing_id: str
    formal_number: str
    handles: tuple[str, ...]
    title: str


class _Facts:
    """What the overview claims are judged against, read once per call."""

    def __init__(self, found: Any, evidence: Any | None, port: Any) -> None:
        self.found = found
        self.port = port
        self.words = _Words(found)
        self.skeleton = found.skeleton
        chains = _chains(self.words)
        self.main = next((chain for chain in chains if chain.frame_id == sk.MAIN_FRAME), chains[0] if chains else None)
        self.statements = tuple(evidence.all_statements) if evidence is not None else ()
        self.sheets = tuple(evidence.sheets) if evidence is not None else ()
        self.statements_read = bool(found.statements_read and evidence is not None)
        main = self.main
        self.ground = min(main.floors, key=lambda level: abs(_value(level))) if main is not None and main.floors else None
        self.roof = main.roofs[0] if main is not None and main.roofs else None
        self.tiers = self._tiers()
        self.top_options = self._top_options()
        self.counts = [statement for statement in found.stated if statement.kind == "count"]
        self.stated_above = self._stated_number(r"地上\s*({n})\s*层")
        self.stated_below = self._stated_number(r"地下室?\s*({n})\s*层")
        self.stated_local = self._stated_local()
        self.local_runs = self._local_runs()

    # ---- level chain

    def chain_heights(self) -> list[tuple[float, float]]:
        if self.main is None:
            return []
        levels = [level.value_m for level in self.main.sequence if level.value_m is not None]
        return list(zip(levels, levels[1:]))

    def _tiers(self) -> list[_Tier]:
        main = self.main
        if main is None or self.ground is None or self.ground.value_m is None:
            return []
        rows: dict[tuple[float, float], _Tier] = {}
        for registration in self.skeleton.registrations:
            if registration.view_type != "column_plan" or registration.level.kind != "range":
                continue
            if main.zone_id not in registration.zone_ids:
                continue
            ends = _ends(registration)
            lower, upper = ends.get("lower"), ends.get("upper")
            if upper is None or upper.value_m is None:
                continue
            low = lower.value_m if lower is not None and lower.value_m is not None else None
            key = (low if low is not None else -1e9, upper.value_m)
            rows.setdefault(key, _Tier(
                lower=low if low is not None else self.ground.value_m,
                upper=upper.value_m,
                drawing_id=registration.drawing_id,
                formal_number=registration.formal_number,
                handles=tuple(self.words.title_handles(registration)),
                title=registration.title or "",
            ))
        tiers = sorted(rows.values(), key=lambda tier: tier.upper)
        if not tiers or abs(tiers[0].lower - self.ground.value_m) > TOL_M and tiers[0].lower > self.ground.value_m:
            return []
        for lower, upper in zip(tiers, tiers[1:]):
            if abs(upper.lower - lower.upper) > TOL_M:
                return []
        if self.roof is not None and self.roof.value_m is not None and abs(tiers[-1].upper - self.roof.value_m) > TOL_M:
            return []
        first = tiers[0]
        tiers[0] = _Tier(self.ground.value_m, first.upper, first.drawing_id, first.formal_number, first.handles, first.title)
        return tiers

    def _top_options(self) -> list[sk.Level]:
        """Structural levels between the top whole-grid floor and the lowest roof (rooms, landings):
        the other tops the top storey may be counted to."""

        main = self.main
        if main is None or not main.floors or self.roof is None or self.roof.value_m is None:
            return []
        top = main.floors[-1].value_m
        return sorted((
            level for level in self.skeleton.levels
            if level.frame_id == main.frame_id and level.value_m is not None and level.nature == sk.NATURE_STRUCTURAL
            and level.status in (sk.LEVEL_STATED, sk.LEVEL_BORROWED) and level.role != sk.ROLE_FLOOR
            and top + TOL_M < level.value_m < self.roof.value_m - TOL_M
        ), key=_value)

    def _local_runs(self) -> list[tuple[str, list[sk.Level], int]]:
        """Per local zone above the lowest roof: its floors and roofs, and the column plans that span it."""

        main = self.main
        if main is None or self.roof is None or self.roof.value_m is None:
            return []
        roof = self.roof.value_m
        runs = []
        for zone in self.skeleton.zones:
            if zone.frame_id != main.frame_id or zone.zone_id == main.zone_id:
                continue
            levels: dict[float, sk.Level] = {}
            for level in self.skeleton.levels:
                if (
                    _solid(level) and level.role in (sk.ROLE_FLOOR, sk.ROLE_ROOF) and level.value_m > roof + TOL_M
                    and zone.zone_id in level.zone_ids and main.zone_id not in level.zone_ids
                ):
                    levels.setdefault(round(level.value_m, 3), level)
            if not levels:
                continue
            tiers = 0
            for registration in self.skeleton.registrations:
                if registration.view_type != "column_plan" or registration.level.kind != "range":
                    continue
                if zone.zone_id not in registration.zone_ids or main.zone_id in registration.zone_ids:
                    continue
                lower = _ends(registration).get("lower")
                if lower is not None and lower.value_m is not None and lower.value_m >= roof - TOL_M:
                    tiers += 1
            runs.append((self.words.zones.get(zone.zone_id, zone.zone_id), sorted(levels.values(), key=_value), tiers))
        return runs

    # ---- statements

    def _stated_number(self, pattern: str) -> tuple[int, Any] | None:
        compiled = re.compile(pattern.format(n=_NUMERAL))
        for statement in self.counts:
            match = compiled.search(statement.text)
            if match:
                number = _count_number(match.group(1))
                if number is not None:
                    return number, statement
        return None

    def _stated_local(self) -> tuple[int, str, Any] | None:
        compiled = re.compile(rf"局部([\u4e00-\u9fff]{{0,8}}?)({_NUMERAL})\s*层")
        for statement in self.counts:
            match = compiled.search(statement.text)
            if match:
                number = _count_number(match.group(2))
                if number is not None:
                    return number, match.group(1), statement
        return None

    def stated(self, kinds: Sequence[re.Pattern[str]], *, words: Sequence[tuple[str, re.Pattern[str]]]) -> list[tuple[tuple[str, ...], Any]]:
        """Statements that state a type of ``words`` with one of ``kinds`` (not in a book title, not a condition)."""

        found = []
        for statement in self.statements:
            text = _plain(statement.text)
            for pattern in kinds:
                match = pattern.search(text)
                if match is None or _CONDITIONAL.search(text[:match.start()][-6:]):
                    continue
                types = _words_of(match.group(1), words)
                if types:
                    found.append((types, statement))
                    break
        return found

    def local_foundations(self) -> list[tuple[tuple[str, ...], Any]]:
        found = []
        for statement in self.statements:
            text = _plain(statement.text)
            if not _LOCAL_PLACE.search(text):
                continue
            types = _words_of(text, _FOUNDATION_WORDS)
            if types and len(types) == 1:
                found.append((types, statement))
        return found

    def area_statements(self) -> list[Any]:
        return [statement for statement in self.statements if _AREA_TEXT.search(_plain(statement.text))]

    def use_statements(self) -> list[tuple[str, Any]]:
        found = []
        for statement in self.statements:
            text = _plain(statement.text)
            for pattern in _USE_STATED:
                match = pattern.search(text)
                if match:
                    found.append((match.group(1), statement))
                    break
        return found

    def use_signals(self) -> list[dict[str, Any]]:
        """Drawing texts that point at a use, one evidence item per drawing (view titles first)."""

        by_drawing: dict[str, list[Any]] = {}
        for statement in self.statements:
            if _USE_SIGNAL.search(_plain(statement.text)):
                by_drawing.setdefault(statement.drawing_id, []).append(statement)
        items: dict[str, dict[str, Any]] = {}
        for drawing_id, statements in by_drawing.items():
            ranked = sorted(statements, key=lambda item: 0 if item.source_kind == "view_title" else 1)
            handles = list(dict.fromkeys(handle for item in ranked[:2] for handle in item.handles))
            items[drawing_id] = {
                **self.ref(drawing_id, ranked[0].formal_number, handles),
                "text": _clip(ranked[0].text, TEXT_MAX),
            }
        for sheet in self.sheets:
            if sheet.drawing_id in items or not _USE_SIGNAL.search(sheet.title or ""):
                continue
            handles = self._title_handles(sheet.drawing_id, sheet.title)
            if handles:
                items[sheet.drawing_id] = {
                    **self.ref(sheet.drawing_id, sheet.formal_number, handles),
                    "text": _clip(f"图名：{sheet.title}", TEXT_MAX),
                }
        order = self.words.order
        return [items[key] for key in sorted(items, key=lambda drawing_id: (order.get(drawing_id, len(order)), drawing_id))]

    def _title_handles(self, drawing_id: str, title: str) -> list[str]:
        wanted = "".join(str(title or "").split())
        handles = []
        try:
            for row in self.port.iter_entity_rows(drawing_id):
                text = row.get("text")
                content = text.get("content") if isinstance(text, Mapping) else text
                if content and "".join(str(content).split()) == wanted and row.get("handle"):
                    handles.append(str(row["handle"]))
        except Exception:  # a sheet that cannot be read gives no title handle; the signal is only left out
            return []
        return handles[:2]

    # ---- evidence

    def ref(self, drawing_id: str, formal_number: str | None, handles: Sequence[str]) -> dict[str, Any]:
        return {"drawing_id": self.words.cite(drawing_id, formal_number), "handles": list(handles[:HANDLES_MAX])}

    def said(self, statement: Any) -> dict[str, Any]:
        return {**self.ref(statement.drawing_id, statement.formal_number, statement.handles), "text": _clip(statement.text, TEXT_MAX)}

    def level_ref(self, level: sk.Level) -> dict[str, Any] | None:
        ranked = self.words.ranked(level)
        if not ranked:
            return None
        source = ranked[0]
        return {**self.ref(source.drawing_id, source.formal_number, source.handles), "text": _clip(source.text, TEXT_MAX)}

    def tier_ref(self, tier: _Tier) -> dict[str, Any]:
        return {**self.ref(tier.drawing_id, tier.formal_number, tier.handles), "text": _clip(tier.title, TEXT_MAX)}

    def level_at(self, value: float) -> sk.Level | None:
        found = [level for level in self.skeleton.levels if level.value_m is not None and abs(level.value_m - value) <= TOL_M / 2]
        if not found:
            return None
        return sorted(found, key=lambda level: (
            level.frame_id != sk.MAIN_FRAME, level.nature != sk.NATURE_STRUCTURAL, level.zone_status == sk.ZONE_ROOM_ONLY,
        ))[0]

    def number(self, drawing_id: str) -> str:
        return self.words.cite(drawing_id)


# --------------------------------------------------------------------------- verdicts


@dataclass
class _Verdict:
    verdict: str
    drawing: str
    reason: str
    evidence: list[dict[str, Any]]
    severity: str | None = None


def _unique(items: Sequence[dict[str, Any] | None]) -> list[dict[str, Any]]:
    seen: set[tuple[str, tuple[str, ...]]] = set()
    out = []
    for item in items:
        if not item:
            continue
        key = (item["drawing_id"], tuple(item.get("handles") or ()))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out[:EVIDENCE_MAX]


def _close(a: float, b: float, tol: float = TOL_M) -> bool:
    return abs(a - b) <= tol


def _judge(claim: _Claim, facts: _Facts, plan_above: int | None) -> _Verdict:
    if claim.kind == "count":
        if claim.part == "地下":
            return _basement_count(claim, facts)
        if claim.local is not None:
            return _local_count(claim, facts, plan_above)
        return _above_count(claim, facts)
    if claim.kind == "height":
        if claim.storey == "basement":
            return _basement_height(claim, facts)
        return _storey_height(claim, facts)
    if claim.kind == "building_height":
        return _building_height(claim, facts)
    if claim.kind == "level":
        return _level(claim, facts)
    if claim.kind == "datum":
        return _datum(claim, facts)
    if claim.kind == "area":
        return _area_verdict(claim, facts)
    if claim.kind == "structure":
        return _structure(claim, facts)
    if claim.kind == "foundation":
        return _foundation(claim, facts)
    return _use(claim, facts)


def _count_basis(facts: _Facts) -> tuple[int | None, int | None, str]:
    tiers = len(facts.tiers) or None
    floors = len(facts.chain_heights()) or None
    parts = []
    if tiers:
        parts.append(f"按柱平面图分段（{'、'.join(dict.fromkeys(facts.number(tier.drawing_id) for tier in facts.tiers))}）为 {tiers} 层")
    if floors:
        levels = "、".join(_m(level.value_m) or "" for level in facts.main.sequence)
        parts.append(f"按每个楼面标高各算一层（{levels}）为 {floors} 层")
    return tiers, floors, "，".join(parts)


def _above_count(claim: _Claim, facts: _Facts) -> _Verdict:
    value = int(claim.value or 0)
    tiers, floors, basis = _count_basis(facts)
    stated = facts.stated_above
    evidence = [facts.said(stated[1])] if stated else []
    evidence += [facts.tier_ref(tier) for tier in facts.tiers[:2]]
    if claim.part != "地上":
        said = f"图纸只写“{_clip(stated[1].text, 40)}”（{facts.number(stated[1].drawing_id)}）" if stated else "图纸没写层数"
        explained = value in {tiers, floors, stated[0] if stated else None}
        return _Verdict(
            BASIS_UNDECLARED if explained else NEEDS_REVIEW, said,
            f"{said}，没有分{claim.part}写层数；{basis or '标高链不全'}；方案“{claim.label}”"
            + ("可由标高链解释，但哪部分算" + claim.part + "图纸没写，属口径未声明" if explained else "对不上，需人工核对"),
            evidence,
        )
    if stated and stated[0] == value:
        return _Verdict(CONSISTENT, f"图纸写明“{_clip(stated[1].text, 40)}”", f"与 {facts.number(stated[1].drawing_id)} 写明的地上 {value} 层一致", evidence[:2])
    said = f"图纸写“{_clip(stated[1].text, 40)}”（{facts.number(stated[1].drawing_id)}）" if stated else "图纸没写地上层数"
    if value in {tiers, floors}:
        return _Verdict(
            BASIS_UNDECLARED, said,
            f"{said}；{basis}；方案的 {value} 层只在其中一种计法下成立，图纸没写哪些标高计为一层，属口径未声明，不是冲突",
            evidence,
        )
    if stated:
        return _Verdict(
            CONFLICT, said,
            f"{said}，方案写地上 {value} 层；{basis or '标高链'}也推不出 {value} 层",
            evidence[:1] + evidence[1:3],
        )
    return _Verdict(NEEDS_REVIEW, said, f"{said}；{basis or '标高链不全'}，与方案 {value} 层对不上，需人工核对计数口径", evidence)


def _local_count(claim: _Claim, facts: _Facts, plan_above: int | None) -> _Verdict:
    value = int(claim.value or 0)
    stated = facts.stated_local
    base = plan_above or (facts.stated_above[0] if facts.stated_above else None) or len(facts.tiers) or None
    runs = facts.local_runs
    evidence: list[dict[str, Any] | None] = []
    if stated:
        evidence.append(facts.said(stated[2]))
    explain: set[int] = set()
    notes = []
    for where, levels, tiers in runs:
        steps = "、".join(_m(level.value_m) or "" for level in levels)
        notes.append(f"{where}在主屋面 {_m(facts.roof.value_m)} 以上有 {steps}（{len(levels)} 段{f'，柱平面图分 {tiers} 段' if tiers else ''}）")
        if base:
            explain.add(base + len(levels))
            if tiers:
                explain.add(base + tiers)
        evidence.extend(facts.level_ref(level) for level in levels[1:])
    for registration in facts.skeleton.registrations:
        if registration.view_type == "column_plan" and registration.level.kind == "range" and facts.main is not None:
            if facts.main.zone_id not in registration.zone_ids and registration.zone_ids:
                lower = _ends(registration).get("lower")
                if lower is not None and lower.value_m is not None and facts.roof is not None and lower.value_m >= facts.roof.value_m - TOL_M:
                    evidence.append({
                        **facts.ref(registration.drawing_id, registration.formal_number, facts.words.title_handles(registration)),
                        "text": _clip(registration.title, TEXT_MAX),
                    })
    said = f"图纸写“{_clip(stated[2].text, 40)}”（{facts.number(stated[2].drawing_id)}）" if stated else "图纸没写局部层数"
    if stated and stated[0] == value:
        return _Verdict(CONSISTENT, said, f"与图纸写明的局部 {value} 层一致", _unique(evidence[:1]))
    if value in explain:
        counted = "；".join(notes)
        return _Verdict(
            BASIS_UNDECLARED, said,
            f"{said}；{counted}；按柱分段与按楼面标高计分别得 {'、'.join(str(item) for item in sorted(explain))} 层，"
            f"方案 {value} 层可由标高链解释，但图纸没写局部层数按哪些标高计，属口径未声明，不判冲突",
            _unique(evidence),
        )
    if stated:
        return _Verdict(
            CONFLICT, said,
            f"{said}，方案写局部 {value} 层，标高链按各种计法得 {'、'.join(str(item) for item in sorted(explain)) or '无'} 层，推不出 {value} 层",
            _unique(evidence),
        )
    return _Verdict(NEEDS_REVIEW, said, f"{said}；{'；'.join(notes) or '主屋面以上没有局部标高'}，需人工核对", _unique(evidence))


def _below_facts(facts: _Facts) -> tuple[list[sk.Level], list[Any], list[sk.Level], list[dict[str, Any]]]:
    main = facts.main
    ground = facts.ground
    basement = [
        level for level in (main.floors if main is not None else ())
        if ground is not None and _value(level) < _value(ground) - sk.LEVEL_TOL_M
    ]
    views = [
        registration for registration in _underground_views(facts.words)
        if registration.zone_ids and (main is None or main.zone_id not in registration.zone_ids)
    ]
    bottoms = sorted((
        level for level in facts.skeleton.levels
        if level.value_m is not None and level.value_m < -sk.LEVEL_TOL_M and level.nature == sk.NATURE_BOTTOM
    ), key=lambda level: -_value(level))
    evidence = [
        {**facts.ref(registration.drawing_id, registration.formal_number, facts.words.title_handles(registration)),
         "text": _clip(registration.title, TEXT_MAX)}
        for registration in views[:2]
    ]
    evidence.extend(facts.level_ref(level) for level in bottoms[:2])
    return basement, views, bottoms, evidence


def _below_text(facts: _Facts, views: Sequence[Any], bottoms: Sequence[sk.Level]) -> str:
    ground = _m(facts.ground.value_m) if facts.ground is not None else "±0.000"
    text = f"图纸在 {ground} 以下没有楼面标高"
    if views:
        named = "、".join(
            f"{_clip(registration.title, 30)}（{facts.number(registration.drawing_id)}，{facts.words.zone_list(registration.zone_ids)}）"
            for registration in views[:2]
        )
        text += f"，只有局部地下部分：{named}"
    if bottoms:
        text += f"；底标高只有 {'、'.join(_m(level.value_m) or '' for level in bottoms)}"
    return text


def _basement_count(claim: _Claim, facts: _Facts) -> _Verdict:
    value = int(claim.value or 0)
    basement, views, bottoms, evidence = _below_facts(facts)
    stated = facts.stated_below
    if stated:
        said = f"图纸写“{_clip(stated[1].text, 40)}”（{facts.number(stated[1].drawing_id)}）"
        if stated[0] == value:
            return _Verdict(CONSISTENT, said, f"与图纸写明的地下 {value} 层一致", [facts.said(stated[1])])
        if value != len(basement):
            return _Verdict(CONFLICT, said, f"{said}，方案写地下 {value} 层", _unique([facts.said(stated[1]), *evidence]))
    if basement:
        verdict = BASIS_UNDECLARED if value == len(basement) else NEEDS_REVIEW
        levels = "、".join(_m(level.value_m) or "" for level in basement)
        return _Verdict(verdict, "图纸没写地下层数", f"图纸没写地下层数；地下楼面标高 {levels}（{len(basement)} 层），与方案 {value} 层{'相符但口径未声明' if verdict == BASIS_UNDECLARED else '不符，需人工核对'}", _unique([facts.level_ref(level) for level in basement]))
    text = _below_text(facts, views, bottoms)
    if views and (claim.local is not None or value == 1):
        return _Verdict(
            BASIS_UNDECLARED, text,
            f"{text}；图纸没写这一局部是否算一层，方案“{claim.label}”只能对应局部地下部分，没有闭合的地下层图纸依据",
            _unique(evidence),
        )
    return _Verdict(NEEDS_REVIEW, text, f"{text}；与方案“{claim.label}”对不上，需人工核对", _unique(evidence))


def _basement_height(claim: _Claim, facts: _Facts) -> _Verdict:
    value = claim.value or 0.0
    basement, views, bottoms, evidence = _below_facts(facts)
    if basement and facts.ground is not None:
        lowest = basement[-1] if len(basement) == 1 else basement[0]
        height = round(_value(facts.ground) - _value(lowest), 3)
        if _close(height, value):
            return _Verdict(BASIS_UNDECLARED, "图纸没写地下层高", f"地下楼面 {_m(lowest.value_m)} 至 {_m(facts.ground.value_m)} 相差 {_num(height)} m（推出），与方案一致但图纸没写层高", _unique([facts.level_ref(lowest), facts.level_ref(facts.ground)]))
        return _Verdict(NEEDS_REVIEW, "图纸没写地下层高", f"地下楼面 {_m(lowest.value_m)} 至 {_m(facts.ground.value_m)} 相差 {_num(height)} m（推出），与方案 {_num(value)} m 不符，需人工核对", _unique([facts.level_ref(lowest), facts.level_ref(facts.ground)]))
    text = _below_text(facts, views, bottoms)
    return _Verdict(
        BASIS_UNDECLARED, text,
        f"{text}；地下层高无法由标高链推出，方案 {_num(value)} m 没有闭合的图纸依据，局部构件或基础的标高不能当统一的地下层高",
        _unique(evidence),
    )


def _storey_height(claim: _Claim, facts: _Facts) -> _Verdict:
    value = claim.value or 0.0
    tiers = facts.tiers
    chain = facts.chain_heights()
    stated = facts.stated_above
    counted = bool(tiers) and (stated is None or stated[0] == len(tiers))
    heights = [round(tier.upper - tier.lower, 3) for tier in tiers]
    steps = "、".join(f"{_m(low)}→{_m(high)}：{_num(round(high - low, 3))}" for low, high in chain)
    chain_note = f"相邻楼面标高差（{steps}）不是层高" if chain else ""
    basis = f"按图纸写明的地上 {stated[0]} 层与柱平面图分段" if stated and counted else "按柱平面图分段"
    storey = claim.storey
    if storey == "max" and heights:
        target = max(heights)
        index = heights.index(target)
    elif storey == "top" and heights:
        index, target = len(heights) - 1, heights[-1]
    elif isinstance(storey, int) and 1 <= storey <= len(heights):
        index, target = storey - 1, heights[storey - 1]
    elif storey in ("all", "standard") and heights:
        middle = heights[1:-1] if storey == "standard" and len(heights) > 2 else heights
        if all(_close(height, value) for height in middle):
            evidence = _unique([facts.tier_ref(tier) for tier in tiers[:3]])
            return _Verdict(CONSISTENT if counted else BASIS_UNDECLARED, f"{basis}各层高 {'、'.join(_num(h) for h in heights)} m", f"{basis}推出各层高 {'、'.join(_num(h) for h in heights)} m", evidence)
        return _Verdict(NEEDS_REVIEW, f"{basis}各层高 {'、'.join(_num(h) for h in heights)} m", f"{basis}推出各层高 {'、'.join(_num(h) for h in heights)} m，与方案“{claim.label}”不全相同，需人工核对；{chain_note}", _unique([facts.tier_ref(tier) for tier in tiers[:3]]))
    else:
        index, target = None, None
    if index is not None and target is not None:
        tier = tiers[index]
        where = f"第 {index + 1} 层 {_m(tier.lower)}→{_m(tier.upper)}（{facts.number(tier.drawing_id)}《{_clip(tier.title, 30)}》）高 {_num(target)} m（推出）"
        evidence = _unique([facts.tier_ref(tier), _level_source(facts, tier.upper), _level_source(facts, tier.lower)])
        if _close(target, value):
            verdict = CONSISTENT if counted else BASIS_UNDECLARED
            reason = f"{basis}，{where}，与方案一致" + (f"；{chain_note}" if index == 0 and chain_note else "")
            return _Verdict(verdict, where, reason, evidence[:2])
        if index == len(tiers) - 1:
            for option in facts.top_options:
                height = round(option.value_m - tier.lower, 3)
                if _close(height, value):
                    alt = facts.level_ref(option)
                    roof = _level_source(facts, tier.upper)
                    return _Verdict(
                        BASIS_UNDECLARED, where,
                        f"{basis}，{where}；方案 {_num(value)} m 只对得上 {_m(tier.lower)}→{_m(option.value_m)}"
                        f"（{_m(option.value_m)} {facts.words.where(option)}），按主屋面 {_m(tier.upper)} 为 {_num(target)} m；"
                        "方案没说明顶层算到哪个标高，属口径未声明",
                        _unique([facts.tier_ref(tier), roof, alt]),
                    )
        for low, high in chain:
            if _close(round(high - low, 3), value):
                return _Verdict(
                    BASIS_UNDECLARED, where,
                    f"{basis}，{where}；方案 {_num(value)} m 只等于相邻楼面标高差 {_m(low)}→{_m(high)}，是把每个楼面都算一层的口径，图纸没写，属口径未声明",
                    evidence[:2] + _unique([_level_source(facts, low), _level_source(facts, high)]),
                )
        return _Verdict(
            NEEDS_REVIEW, where,
            f"{basis}，{where}，与方案 {_num(value)} m 不符，标高链的其他计法也推不出；图纸没写层高，需人工核对方案口径",
            evidence,
        )
    for low, high in chain:
        if _close(round(high - low, 3), value):
            return _Verdict(
                BASIS_UNDECLARED, "图纸没写层高",
                f"方案“{claim.label}”只等于相邻楼面标高差 {_m(low)}→{_m(high)}；图纸没写层高与层数计法，属口径未声明",
                _unique([_level_source(facts, low), _level_source(facts, high)]),
            )
    return _Verdict(NEEDS_REVIEW, "图纸没写层高", f"图纸没写层高，标高链也推不出“{claim.label}”，需人工核对", [])


def _level_source(facts: _Facts, value: float) -> dict[str, Any] | None:
    level = facts.level_at(value)
    return facts.level_ref(level) if level is not None else None


def _building_height(claim: _Claim, facts: _Facts) -> _Verdict:
    value = claim.value or 0.0
    stated = [item for item in facts.found.stated if item.kind == "height" and re.search(r"高度", item.text)]
    for statement in stated:
        numbers = [float(item) for item in _LENGTH.findall(statement.text)]
        if numbers:
            evidence = [facts.said(statement)]
            if any(_close(number, value) for number in numbers):
                return _Verdict(CONSISTENT, f"图纸写明“{_clip(statement.text, 40)}”", "与图纸写明的高度一致", evidence)
            return _Verdict(CONFLICT, f"图纸写明“{_clip(statement.text, 40)}”", f"图纸写明“{_clip(statement.text, 40)}”（{facts.number(statement.drawing_id)}），方案写 {_num(value)} m", evidence)
    roofs = [level for level in facts.skeleton.levels if level.role == sk.ROLE_ROOF and level.value_m is not None]
    for level in sorted(roofs, key=_value):
        if abs(level.value_m - value) <= 0.06:
            return _Verdict(
                BASIS_UNDECLARED, "图纸没写建筑高度",
                f"图纸没写建筑高度；方案 {_num(value)} m 与屋面标高 {facts.words.label(level)}（{facts.words.where(level)}）相近，"
                "从室外地面还是 ±0.000 算、算到结构面还是女儿墙，口径未声明",
                _unique([facts.level_ref(level)]),
            )
    tops = "、".join(facts.words.label(level) for level in sorted(roofs, key=_value)[:3])
    return _Verdict(NEEDS_REVIEW, "图纸没写建筑高度", f"图纸没写建筑高度；屋面标高 {tops or '未读到'}，与方案 {_num(value)} m 对不上，需人工核对口径", _unique([facts.level_ref(level) for level in roofs[:2]]))


def _level(claim: _Claim, facts: _Facts) -> _Verdict:
    value = claim.value or 0.0
    level = facts.level_at(value)
    if level is None:
        return _Verdict(NEEDS_REVIEW, f"骨架里没有 {_m(value)}", f"整套图的标高骨架里没有 {_m(value)}（立面、剖面、详图未读），需人工核对", [])
    ref = facts.level_ref(level)
    where = facts.words.where(level)
    if level.zone_status == sk.ZONE_ROOM_ONLY or not any(zone in facts.words.frame_zone.values() for zone in level.zone_ids):
        return _Verdict(BASIS_UNDECLARED, f"{facts.words.label(level)}：{where}", f"图纸的 {facts.words.label(level)} 只用于 {where}，方案把它写成“{claim.part}标高”，适用范围未声明", _unique([ref]))
    return _Verdict(CONSISTENT, f"{facts.words.label(level)}：{where}", f"图纸写明 {facts.words.label(level)}（{where}）", _unique([ref]))


def _datum(claim: _Claim, facts: _Facts) -> _Verdict:
    datum = facts.skeleton.datum
    value = claim.value or 0.0
    if datum is None or datum.absolute_m is None or datum.status != sk.DATUM_STATED or not datum.sources:
        return _Verdict(NEEDS_REVIEW, "图纸没读到 ±0.000 的绝对标高", "图纸说明里没读到 ±0.000 相当于的绝对标高（或写法不一致），需人工核对", [])
    drawing_id, number, handles, text = datum.sources[0]
    evidence = [{**facts.ref(drawing_id, number, handles), "text": _clip(text, TEXT_MAX)}]
    said = f"图纸写明“{_clip(text, 40)}”（{facts.number(drawing_id)}）"
    if _close(datum.absolute_m, value, 0.001):
        return _Verdict(CONSISTENT, said, said, evidence)
    return _Verdict(CONFLICT, said, f"{said}，方案写 {_num(value)} m", evidence)


def _area_verdict(claim: _Claim, facts: _Facts) -> _Verdict:
    stated = facts.area_statements()
    if stated:
        return _Verdict(NEEDS_REVIEW, "图纸写有面积", f"图纸写有面积（{facts.number(stated[0].drawing_id)}“{_clip(stated[0].text, 40)}”），需人工比对", _unique([facts.said(item) for item in stated[:2]]))
    overview = [facts.said(statement) for statement in facts.counts[:1]]
    sheets = len(facts.sheets) or len(facts.found.sheets)
    read = f"整套结构图（{sheets} 张）的说明与表格里没有“建筑面积”" if facts.statements_read else "结构图纸一般不写建筑面积"
    shown = f"，图纸的工程概况只写到“{_clip(facts.counts[0].text, 30)}”（{facts.number(facts.counts[0].drawing_id)}）" if facts.counts else ""
    return _Verdict(
        NOT_CHECKABLE, "结构图没有面积数据",
        f"{read}{shown}；面积需用建筑图或报建资料核对，结构图纸无法核对",
        overview,
    )


def _structure(claim: _Claim, facts: _Facts) -> _Verdict:
    stated = facts.stated(_STRUCTURE_STATED, words=_STRUCTURE_WORDS)
    if not stated:
        return _Verdict(NEEDS_REVIEW, "图纸说明里没读到结构形式", "图纸说明里没读到写明的结构形式，需人工核对", [])
    types, statement = stated[0]
    said = f"图纸写明“{_clip(statement.text, 40)}”（{facts.number(statement.drawing_id)}）"
    evidence = [facts.said(statement)]
    if set(claim.words) <= set(types):
        return _Verdict(CONSISTENT, said, f"{said}，与方案一致", evidence)
    if not set(claim.words) & set(types):
        return _Verdict(CONFLICT, said, f"{said}，方案写“{'、'.join(claim.words)}”", evidence)
    return _Verdict(NEEDS_REVIEW, said, f"{said}，方案写“{'、'.join(claim.words)}”，只部分相同，需人工核对", evidence)


def _foundation(claim: _Claim, facts: _Facts) -> _Verdict:
    stated = facts.stated(_FOUNDATION_STATED, words=_FOUNDATION_WORDS)
    local = facts.local_foundations()
    drawing_main = tuple(dict.fromkeys(word for types, _statement in stated for word in types))
    drawing_local = tuple(dict.fromkeys(word for types, _statement in local for word in types))
    evidence = _unique([*(facts.said(statement) for _types, statement in stated[:2]), *(facts.said(statement) for _types, statement in local[:2])])
    parts: list[tuple[str, str]] = []
    if claim.words:
        main_said = (
            f"图纸写明“{_clip(stated[0][1].text, 30)}”（{facts.number(stated[0][1].drawing_id)}）" if stated else "图纸说明里没读到基础形式"
        )
        if not drawing_main:
            parts.append((NEEDS_REVIEW, f"{main_said}，方案写{'、'.join(claim.words)}"))
        elif set(claim.words) <= set(drawing_main):
            parts.append((CONSISTENT, f"{main_said}，与方案{'、'.join(claim.words)}一致"))
        elif not set(claim.words) & set(drawing_main):
            parts.append((CONFLICT, f"{main_said}，方案写{'、'.join(claim.words)}"))
        else:
            parts.append((NEEDS_REVIEW, f"{main_said}，方案写{'、'.join(claim.words)}，只部分相同"))
    if claim.local_words:
        if set(claim.local_words) <= set(drawing_local) | set(drawing_main):
            where = f"“{_clip(local[0][1].text, 24)}”（{facts.number(local[0][1].drawing_id)}）" if local else "图纸写明的基础形式"
            parts.append((CONSISTENT, f"方案局部{'、'.join(claim.local_words)}与图纸{where}相符"))
        else:
            parts.append((NEEDS_REVIEW, f"方案局部{'、'.join(claim.local_words)}在图纸里没读到对应的局部基础"))
    verdict = max((item[0] for item in parts), key=lambda item: _RANK[item], default=NEEDS_REVIEW)
    drawing = "、".join(drawing_main) + (f"（局部{'、'.join(drawing_local)}）" if drawing_local else "") or "没读到"
    return _Verdict(verdict, f"图纸：{drawing}", "；".join(text for _verdict, text in parts), evidence)


def _use(claim: _Claim, facts: _Facts) -> _Verdict:
    stated = facts.use_statements()
    if stated:
        word, statement = stated[0]
        said = f"图纸写“{_clip(statement.text, 40)}”（{facts.number(statement.drawing_id)}）"
        verdict = CONSISTENT if word in claim.text or claim.text in word else NEEDS_REVIEW
        return _Verdict(verdict, said, f"{said}，方案写“{claim.text}”" + ("" if verdict == CONSISTENT else "，需人工核对"), [facts.said(statement)])
    signals = facts.use_signals()
    if signals:
        texts = "、".join(f"{item['drawing_id']}“{_clip(item['text'], 24)}”" for item in signals[:4])
        fits = bool(_INDUSTRIAL.search(claim.text)) == bool(any(_INDUSTRIAL.search(item["text"]) for item in signals))
        if fits:
            return _Verdict(
                NOT_CHECKABLE, "图纸没有写明用途",
                f"结构图没有写明建筑用途；只有 {texts} 等构造信号与“{claim.text}”相容，只能间接支持，不能当用途的图纸事实",
                signals[:4], "low",
            )
        return _Verdict(NEEDS_REVIEW, "图纸没有写明用途", f"结构图没有写明用途；{texts} 等构造信号与方案“{claim.text}”不相称，需人工核对", signals[:4])
    return _Verdict(NOT_CHECKABLE, "图纸没有写明用途", "结构图没有写明建筑用途，也没有读到与用途有关的构造；用途无法由结构图核对", [], "low")


# --------------------------------------------------------------------------- closure, records, envelope


def _closure(claims: Sequence[_Claim]) -> list[dict[str, Any]]:
    """Each stated total against its parts: 地上 + 地下, else 主楼 + 裙房 (+ 地下)."""

    areas = [claim for claim in claims if claim.kind == "area" and claim.value is not None and not claim.source.transcript]
    totals = [claim for claim in areas if claim.part == "总"]
    parts: dict[str, _Claim] = {}
    for claim in areas:
        if claim.part in ("地上", "地下", "主楼", "裙房"):
            parts.setdefault(claim.part, claim)
    if not totals or not parts:
        return []
    rows = []
    for total in totals[:1]:
        if "地上" in parts and "地下" in parts:
            used = [parts["地上"], parts["地下"]]
        else:
            used = [parts[key] for key in ("主楼", "裙房", "地下") if key in parts]
        if len(used) < 2 and not any(_close(claim.value, total.value, AREA_TOL) for claim in used):
            continue
        whole = round(sum(claim.value for claim in used), 2)
        alone = [claim for claim in used if _close(claim.value, total.value, AREA_TOL)]
        others = [claim for claim in used if claim not in alone and claim.value > AREA_TOL]
        closed = _close(whole, total.value, AREA_TOL)
        listed = "、".join(f"{claim.part} {_area(claim.value)}" for claim in used)
        if closed:
            rows.append({"verdict": "closed", "statement": f"{listed} 之和 {_area(whole)} 与总建筑面积 {_area(total.value)} 闭合"})
            continue
        if alone and others:
            statement = (
                f"{alone[0].part}建筑面积 {_area(alone[0].value)} m² 已等于总建筑面积 {_area(total.value)} m²，"
                f"又另列{'、'.join(f'{claim.part}建筑面积 {_area(claim.value)} m²' for claim in others)}：分项相加 {_area(whole)} m²，"
                f"比总面积多 {_area(whole - total.value)} m²；若{others[0].part}面积含在{alone[0].part}内，方案未注明，算术口径不闭合"
            )
        else:
            statement = f"{listed} 之和 {_area(whole)} m² 与总建筑面积 {_area(total.value)} m² 不符（差 {_area(whole - total.value)} m²）"
        rows.append({
            "verdict": "not_closed",
            "category": "plan_internal",
            "statement": statement,
            "total": _plan_block(total),
            "parts": [{**_plan_block(claim), "part": claim.part, "value": _area(claim.value)} for claim in used],
            "sum": _area(whole),
            "difference": _area(whole - total.value),
        })
    return rows


def _plan_block(claim: _Claim) -> dict[str, Any]:
    source = claim.source
    block: dict[str, Any] = {"section_path": source.section_path, "section": source.section}
    if source.transcript:
        block["source"] = TRANSCRIPT_LABEL
        if source.image:
            block["image"] = source.image
        block["transcript"] = _clip(claim.quote, TEXT_MAX)
        if source.paragraph_id:
            block["paragraph_id"] = source.paragraph_id
    else:
        block["quote"] = claim.quote
        block["paragraph_id"] = source.paragraph_id
    return block


def _anchor(claim: _Claim, rows: Sequence[Any]) -> dict[str, Any] | None:
    """``plan_anchor`` for review.findings.record: the claim's own quote, or for a transcript the
    paragraph before the picture."""

    source = claim.source
    if not source.transcript:
        found = find_quote(rows, claim.quote, source.paragraph_id)
        if found is not None:
            return {"paragraph_id": found[0].paragraph_id, "section": source.section, "quote": claim.quote}
        return None
    for paragraph, _body, label in rows:
        if paragraph.paragraph_id == source.paragraph_id:
            text = _quote(paragraph.text)
            if find_quote(rows, text, paragraph.paragraph_id) is not None:
                return {"paragraph_id": paragraph.paragraph_id, "section": label, "quote": text}
    return None


def _title(topic: str, verdict: str, claims: Sequence[_Claim], value_text: str) -> str:
    labels = "、".join(claim.label for claim in claims)
    spaced = labels + (" " if labels[-1:].isascii() else "")
    if verdict == CONFLICT:
        title = f"{spaced}与图纸写明的不一致"
    elif verdict == NOT_CHECKABLE and topic == "面积":
        title = "面积数据无法由结构图纸核对"
    elif verdict == NOT_CHECKABLE and topic == "用途":
        title = f"用途“{value_text}”在结构图中没有直接依据"
    elif topic == "地下":
        title = f"{spaced}没有闭合的图纸依据，只对应局部地下部分"
    elif topic == "层数":
        title = f"层数“{labels}”的计数口径图纸未声明"
    elif topic in ("层高", "建筑高度"):
        title = f"{spaced}的取值口径图纸未声明"
    else:
        title = f"{labels}：{VERDICT_TEXT[verdict]}"
    return _clip(title, TITLE_MAX)


def _merged(reasons: Sequence[str]) -> str:
    """The reasons of merged claims, each clause once (claims of one topic share the drawing facts)."""

    parts: dict[str, None] = {}
    for reason in reasons:
        for part in reason.split("；"):
            if part.strip():
                parts.setdefault(part.strip())
    return "；".join(parts)


def _records(items: Sequence[tuple[_Claim, _Verdict, str]], closure: Sequence[Mapping[str, Any]], rows: Sequence[Any]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[tuple[_Claim, _Verdict, str]]] = {}
    for claim, verdict, claim_id in items:
        if verdict.verdict in _CATEGORY:
            groups.setdefault((claim.topic, verdict.verdict), []).append((claim, verdict, claim_id))
    order = {topic: position for position, topic in enumerate(_TOPIC_ORDER)}
    records = []
    for (topic, verdict), members in sorted(groups.items(), key=lambda item: (order.get(item[0][0], 99), -_RANK[item[0][1]])):
        claims = [claim for claim, _verdict, _id in members]
        ranked = sorted(claims, key=lambda claim: (claim.source.transcript, claim.part != "总"))
        anchor = next((found for found in (_anchor(claim, rows) for claim in ranked) if found), None)
        if anchor is None:
            continue
        transcript = [claim for claim in claims if claim.source.transcript]
        reason = _merged([item.reason for _claim, item, _id in members])
        if transcript:
            reason = f"（{TRANSCRIPT_LABEL}：{transcript[0].source.image or '方案图片'}“{_clip(transcript[0].quote, 30)}”）{reason}"
        severity = next((item.severity for _claim, item, _id in members if item.severity), None)
        if severity is None:
            severity = "high" if verdict == CONFLICT else "medium"
        evidence = _unique([ref for _claim, item, _id in members for ref in item.evidence])
        finding: dict[str, Any] = {
            "title": _title(topic, verdict, claims, claims[0].text),
            "severity": severity,
            "category": _CATEGORY[verdict],
            "reason": _clip(reason, REASON_MAX),
            "plan_anchor": anchor,
        }
        if evidence:
            finding["evidence"] = [
                {"drawing_id": ref["drawing_id"], "handles": ref["handles"], **({"note": ref["text"]} if ref.get("text") else {})}
                for ref in evidence
            ]
        records.append({"claims": [claim_id for _claim, _verdict, claim_id in members], "verdict": verdict, "finding": finding})
    for row in closure:
        if row.get("verdict") != "not_closed":
            continue
        part = row["parts"][0]
        if not part.get("quote"):
            continue
        anchor = find_quote(rows, part["quote"], part.get("paragraph_id"))
        if anchor is None:
            continue
        total = row["total"]
        records.append({"claims": [], "verdict": "not_closed", "finding": {
            "title": "面积分项之和与总建筑面积不闭合",
            "severity": "medium",
            "category": "plan_internal",
            "reason": _clip(f"{row['statement']}（总建筑面积见 {total['section']}“{_clip(total.get('quote'), 40)}”）", REASON_MAX),
            "plan_anchor": {"paragraph_id": anchor[0].paragraph_id, "section": part["section"], "quote": part["quote"]},
        }})
    return records


def _not_checked(other: Sequence[tuple[str, _Source]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for word, source in other:
        for name, pattern, why in _OTHER_GROUPS:
            if pattern.search(word):
                row = grouped.setdefault(name, {"what": name, "fields": [], "sections": [], "why": why})
                if word not in row["fields"]:
                    row["fields"].append(word)
                if source.section_path not in row["sections"]:
                    row["sections"].append(source.section_path)
                break
    rows = []
    for name, _pattern, _why in _OTHER_GROUPS:
        if name in grouped:
            row = grouped[name]
            row["fields"] = "、".join(row["fields"][:6])
            row["sections"] = "、".join(row["sections"][:4])
            rows.append(row)
    return rows[:NOT_CHECKED_MAX]


def _item(claim: _Claim, verdict: _Verdict, claim_id: str, *, evidence_text: bool = True) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": claim_id,
        "topic": claim.topic,
        "claim": claim.label,
        "plan": _plan_block(claim),
        "verdict": verdict.verdict,
        "verdict_text": VERDICT_TEXT[verdict.verdict],
        "drawing": _clip(verdict.drawing, TEXT_MAX + 20),
        "reason": verdict.reason,
    }
    if verdict.evidence:
        item["evidence"] = [
            ref if evidence_text else {key: value for key, value in ref.items() if key != "text"}
            for ref in verdict.evidence
        ]
    return item


def _digest(items: Sequence[tuple[_Claim, _Verdict, str]], closure: Sequence[Mapping[str, Any]], facts: _Facts) -> list[str]:
    tally = {verdict: 0 for verdict in VERDICTS}
    for _claim, verdict, _id in items:
        tally[verdict.verdict] += 1
    lines = ["【结论】" + "、".join(f"{VERDICT_TEXT[verdict]} {tally[verdict]} 条" for verdict in VERDICTS)]
    open_rows = [row for row in closure if row.get("verdict") == "not_closed"]
    if open_rows:
        lines.append(f"【方案内部】面积分项不闭合 {len(open_rows)} 处：{_clip(open_rows[0]['statement'], 90)}")
    lines.append(
        "【记问题】把 to_record 每项的 finding 原样放进 review.findings.record：口径未声明、结构图无法核对是 scope_mismatch，"
        "只有“与图纸冲突”是 drawing_conflict；需人工核对的先读证据再定，仍拿不准记 needs_confirmation"
    )
    cautions = []
    rooms = [level for level in facts.top_options if level.zone_status == sk.ZONE_ROOM_ONLY]
    if rooms:
        cautions.append(f"{'、'.join(_m(level.value_m) or '' for level in rooms)} 只用于{facts.words.where(rooms[0]).removeprefix('仅房间：')}，不能当整层")
    if facts.chain_heights() and facts.tiers:
        cautions.append("相邻楼面标高差不是层高")
    if cautions:
        lines.append("【注意】" + "；".join(cautions))
    return lines


def _overview_paths(parsed: Any) -> list[str]:
    roots = [
        section.path for section in parsed.sections
        if _OVERVIEW_TITLE.search(str(section.title or section.label or ""))
    ]
    wanted: dict[str, None] = {}
    for path in roots:
        for item in sorted(_section_scope(parsed, path)):
            wanted.setdefault(item)
    return list(wanted)


def make_plan_overview_executor(
    plan_inbox: Any | None, port: Any | None, image_reads: Any | None = None,
    catalog_of: Callable[[], Mapping[str, Any]] | None = None,
) -> Callable[..., dict[str, Any]]:
    def execute_plan_overview_check(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        del context
        invalid = schema_error(CAPABILITY_ID, _VALIDATOR, parameters)
        if invalid is not None:
            return invalid
        if plan_inbox is None:
            return wrap_error(CAPABILITY_ID, "precondition_missing", "资料收件箱不可用：工程运行目录未就绪。")
        entry_id = str(parameters.get("inbox_entry_id") or "").strip()
        document = plan_inbox.get_document(entry_id)
        if document is None:
            return wrap_error(
                CAPABILITY_ID, "not_found", f"未知 inbox_entry_id：{entry_id}。",
                recovery_hint="先用 ui.catalog.documents 或 plan.list 取得 inbox_entry_id。",
            )
        try:
            parsed = parse_inbox_document_cached(document)
        except Exception as error:
            return wrap_error(
                CAPABILITY_ID, "precondition_missing", "方案原文无法解析。", details={"reason": type(error).__name__},
            )
        scope: dict[str, Any] = {}
        section = str(parameters.get("section") or "").strip()
        if section:
            path = _section_path_of(parsed, section)
            found_section = next((item for item in parsed.sections if item.path == path), None)
            if found_section is None:
                return wrap_error(
                    CAPABILITY_ID, "not_found", f"方案中没有章节“{section}”。",
                    recovery_hint="先用 plan.sections 查看章节号，再传 section（如 1.2）。",
                )
            paths = sorted(_section_scope(parsed, path))
            scope.update(section_path=path, section=found_section.label or found_section.title)
        else:
            paths = _overview_paths(parsed)
        title = document.title or parsed.title or document.original_name
        if not paths:
            return wrap_empty(
                CAPABILITY_ID, f"《{title}》里没有标题含“概况”“概述”“简介”的章节；用 section 指定工程概况所在章节。",
                {"inbox_entry_id": entry_id, "items": [], "closure": [], "to_record": [], "not_checked": [], "coverage": {}},
                next_hints=[{"tool": "plan.sections", "why": "查看章节号后用 section 指定"}],
            )
        if port is None or not port.drawing_ids():
            return wrap_error(
                CAPABILITY_ID, "precondition_missing", "没有可读的图纸编译产物：工程还没有编译图纸，或运行目录未就绪。",
            )
        catalog = catalog_with(catalog_of() if catalog_of is not None else {}, ((drawing, "", "") for drawing in port.drawing_ids()))
        try:
            drawings = resolve_drawing_scope(parameters.get(DRAWING_IDS_FIELD), catalog)
        except DrawingScopeError as error:
            return drawing_scope_error(CAPABILITY_ID, error)
        named = ScopedPort(port, drawings.ids)
        try:
            found = project_set(named)
        except Exception as error:  # an unreadable set answers as an envelope, not a crash of the turn
            return wrap_error(CAPABILITY_ID, "internal", "所给图纸的标高骨架没有建成。", details={"reason": type(error).__name__})
        try:
            evidence = build_project_evidence(named)
        except Exception:  # the statements only add structure, foundation, use and area facts
            evidence = None
        facts = _Facts(found, evidence, named)
        reading, coverage = _read_plan(parsed, set(paths), image_reads)
        rows = plan_text_rows(parsed)
        plan_above = next(
            (int(claim.value) for claim in reading.claims if claim.kind == "count" and claim.part == "地上" and claim.local is None),
            None,
        )
        items = []
        for position, claim in enumerate(reading.claims[:CLAIMS_MAX], 1):
            verdict = _judge(claim, facts, plan_above)
            if claim.source.transcript and verdict.verdict == CONFLICT:
                verdict = _Verdict(
                    NEEDS_REVIEW, verdict.drawing,
                    f"{verdict.reason}；方案这一处取自{TRANSCRIPT_LABEL}，先用 plan.read_images 看原图再定",
                    verdict.evidence,
                )
            items.append((claim, verdict, f"c{position}"))
        closure = _closure(reading.claims)
        records = _records(items, closure, rows)
        sections = [
            {"section_path": path, "section": next((item.label or item.title for item in parsed.sections if item.path == path), path)}
            for path in paths
        ]
        coverage.update(
            sections=sections,
            drawings={"sheets": len(facts.sheets) or len(found.sheets), "statements_read": facts.statements_read},
            not_compared=NOT_COMPARED,
        )
        tally = {verdict: 0 for verdict in VERDICTS}
        for _claim, verdict, _id in items:
            tally[verdict.verdict] += 1
        breakdown = "、".join(f"{VERDICT_TEXT[verdict]} {tally[verdict]}" for verdict in VERDICTS if tally[verdict])
        open_rows = sum(1 for row in closure if row.get("verdict") == "not_closed")
        where = f"“{scope['section']}”" if scope.get("section") else "工程概况"
        warnings = []
        if not facts.statements_read:
            warnings.append("图纸说明文字没有读全：结构形式、基础形式、用途与面积的结论只依据标高骨架。")
        if coverage["images"].get("transcripts_shown") is False and coverage["images"]["in_sections"]:
            warnings.append("概况章节里的图片转写当前不可用，图片里的概况内容没有核对。")
        elif coverage["images"].get("not_transcribed"):
            warnings.append(f"概况章节里有 {coverage['images']['not_transcribed']} 张图片尚未转写，图片里的内容没有核对。")
        if len(reading.claims) > CLAIMS_MAX:
            warnings.append(f"声明共 {len(reading.claims)} 条，只核对前 {CLAIMS_MAX} 条；用 section 分章核对其余。")
        outside = elsewhere_warning(_stated_elsewhere(port, drawings), catalog, what="层数、层高或标高的图纸依据")
        if outside:
            warnings.append(outside)

        def build(evidence_text: bool, shown: int) -> dict[str, Any]:
            data: dict[str, Any] = {
                "inbox_entry_id": entry_id,
                "digest": _digest(items, closure, facts),
                "items": [_item(claim, verdict, claim_id, evidence_text=evidence_text) for claim, verdict, claim_id in items[:shown]],
                "closure": closure,
                "to_record": records,
                "not_checked": _not_checked(reading.other_labels),
                "coverage": coverage,
            }
            if scope:
                data["scope"] = scope
            if not items:
                return wrap_empty(
                    CAPABILITY_ID,
                    f"《{title}》{where}里没有读到层数、层高、标高、建筑高度、面积、结构形式或用途的声明。",
                    data, warnings=warnings, next_hints=[NEXT_HINTS[2]],
                )
            summary = (
                f"《{title}》{where} {len(items)} 条声明：{breakdown}"
                + (f"；面积分项不闭合 {open_rows} 处（方案内部）" if open_rows else "")
                + f"。按 to_record 记 {len(records)} 条问题，只有“与图纸冲突”记 drawing_conflict。"
            )
            truncated = shown < len(items) or len(reading.claims) > CLAIMS_MAX
            wrap = wrap_truncated if truncated else wrap_ok
            return wrap(
                CAPABILITY_ID, summary, data,
                counts=empty_counts(total=len(reading.claims), returned=shown, truncated=truncated),
                warnings=warnings, next_hints=NEXT_HINTS,
            )

        envelope = build(True, len(items))
        if host_rendered_bytes(envelope) > RESPONSE_BUDGET:
            envelope = build(False, len(items))
        shown = len(items)
        while shown > 1 and host_rendered_bytes(envelope) > RESPONSE_BUDGET:
            shown -= 1
            envelope = build(False, shown)
        return envelope

    execute_plan_overview_check.capability_id = CAPABILITY_ID  # type: ignore[attr-defined]
    execute_plan_overview_check.enabled = True  # type: ignore[attr-defined]
    execute_plan_overview_check.read_only = True  # type: ignore[attr-defined]
    execute_plan_overview_check.deterministic = True  # type: ignore[attr-defined]
    return execute_plan_overview_check


def _stated_elsewhere(port: Any, drawings: DrawingScope) -> dict[str, int]:
    """Drawing → how many storey-count or height statements and written levels the whole set has
    on it, for the drawings the call did not name (none when the set cannot be read)."""

    try:
        whole = project_set(port)
    except Exception:  # the hint is optional; the answer stands without it
        return {}
    wanted = drawings.upper()
    written = [
        source.drawing_id for level in whole.skeleton.levels for source in level.sources if source.status == "stated"
    ]
    found: dict[str, int] = {}
    for drawing in [statement.drawing_id for statement in whole.stated] + written:
        drawing = str(drawing or "")
        if drawing and drawing.upper() not in wanted:
            found[drawing] = found.get(drawing, 0) + 1
    return found


def executors(
    *, plan_inbox: Any | None = None, compiler_outputs_dir: Any | None = None, image_reads: Any | None = None,
) -> dict[str, Callable[..., dict[str, Any]]]:
    port = CompilerSheetEntityPort(compiler_outputs_dir) if compiler_outputs_dir else None
    return {CAPABILITY_ID: make_plan_overview_executor(
        plan_inbox, port, image_reads, catalog_of=lambda: drawing_catalog(compiler_outputs_dir),
    )}


__all__ = [
    "CAPABILITY_ID",
    "INPUT_SCHEMA",
    "VERDICTS",
    "executors",
    "make_plan_overview_executor",
    "plan_overview_check_spec",
]
