"""P2 extractor for steel and industrial structural members.

Covered objects include crane girders/trusses, brackets, steel beams/columns,
gusset and connection plates, anchors, bolts, welds, and recovered material
schedule rows.  The output is candidate-only and follows ``contracts.py``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.disciplines.structure.extractors._p2_common import (
    SourceFragment,
    conditions_from_text,
    iter_local_fragments,
    iter_source_fragments,
    make_p2_candidate,
    modality_from_text,
    normalized_number,
    normalized_unit,
    operator_from_token,
    scope_from_text,
)
from cdm_ir.disciplines.structure.extractors.contracts import make_coverage


EXTRACTOR_ID = "structure_steel_industrial_extractor"

MANIFEST = {
    "id": EXTRACTOR_ID,
    "title": "钢结构与工业构件提取器",
    "discipline": "structure",
    "grammar_layer": "discipline_notation",
    "grammar_layers": ("discipline_notation", "document_rule"),
    "depends_on": ("documents",),
    "consumes": ("documents",),
    "emits": "structure_parameter_rule_candidate",
    "emits_artifact": "steel_industrial_candidates",
    "code_paths": ("cdm_ir/disciplines/structure/extractors/steel_industrial.py",),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "available",
    "entry": "extract_steel_industrial_candidates",
}


_SUBJECT_TERMS = (
    "吊车桁架",
    "吊车梁",
    "钢桁架",
    "钢框架",
    "钢支撑",
    "钢梁",
    "钢柱",
    "牛腿",
    "节点板",
    "连接板",
    "加劲板",
    "端板",
    "柱脚底板",
    "底板",
    "地脚螺栓",
    "预埋锚栓",
    "锚栓",
    "高强度螺栓",
    "高强螺栓",
)
_SUBJECT_RE = re.compile("|".join(map(re.escape, _SUBJECT_TERMS)))
_MARK_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:DCL|DL|GKL|GL|GZ|GT|NT|ZC|HJ|GB|XB|SC|CB|PL)"
    r"[-－]?\d+(?:[-－/]\d+)*(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_GENERIC_TABLE_MARK_RE = re.compile(r"^[A-Za-z]{1,8}[-－]?\d+(?:[-－/]\d+)*$")
_STEEL_GRADE_RE = re.compile(
    r"(?:材质|材料|钢材牌号|钢号)?\s*(?:为|采用|选用|[:：=])?\s*"
    r"(?P<value>Q\d{3}(?:[A-Z]|[A-Z]\d)?(?:[-－][A-Z])?)\b",
    re.IGNORECASE,
)
_SECTION_RE = re.compile(
    r"(?:截面(?:尺寸)?|规格|型钢)\s*(?:为|采用|选用|[:：=])?\s*"
    r"(?P<value>(?:H[NMW]?|HM|HW|HN)\s*\d+(?:\.\d+)?\s*[xX×＊*]\s*"
    r"\d+(?:\.\d+)?(?:\s*[xX×＊*]\s*\d+(?:\.\d+)?){1,2}|"
    r"□\s*\d+(?:\.\d+)?(?:\s*[xX×＊*]\s*\d+(?:\.\d+)?){1,2}|"
    r"(?:工字钢|槽钢|角钢|圆钢|钢管)\s*[A-Za-z]?[0-9.]+(?:\s*[xX×＊*]\s*[0-9.]+){0,3})",
    re.IGNORECASE,
)
_PLATE_THICKNESS_RE = re.compile(
    r"(?P<label>节点板|连接板|加劲板|端板|柱脚底板|底板)"
    r"[^；;。\n]{0,20}?(?:厚度|板厚|厚|t)\s*(?:为|取|[:：=])?\s*"
    r"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>mm|㎜)?",
    re.IGNORECASE,
)
_PLATE_THICKNESS_ALT_RE = re.compile(
    r"(?P<label>节点板|连接板|加劲板|端板|柱脚底板|底板)"
    r"\s*(?:采用|为)?\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>mm|㎜)\s*厚"
)
# 底板 also names a concrete base slab; these words make a thickness belong to concrete work.
_CONCRETE_CONTEXT_RE = re.compile(
    r"保护层|垫层|混凝土|砼|钢筋|筏板|承台|基础|地下室|外墙|侧墙|顶板|楼板|"
    r"防水|迎水|背水|抗渗|找平|面层|砂浆|后浇带|C\d{2}(?!\d)"
)
_STEEL_CONTEXT_RE = re.compile(
    r"钢板|钢柱|钢梁|钢构件|钢结构|柱脚|锚栓|螺栓|焊|加劲|埋件|锚板|"
    r"Q(?:235|345|355|390|420|460)|(?<![A-Za-z])t\s*[=＝]",
    re.IGNORECASE,
)
_ANCHOR_DIAMETER_RE = re.compile(
    r"(?:(?P<label1>地脚螺栓|预埋锚栓|锚栓)[^；;。\n]{0,24}?"
    r"(?:直径|规格)?\s*(?:为|采用|[:：=])?\s*M\s*(?P<value1>\d+(?:\.\d+)?)|"
    r"M\s*(?P<value2>\d+(?:\.\d+)?)\s*(?P<label2>地脚螺栓|预埋锚栓|锚栓))",
    re.IGNORECASE,
)
_ANCHOR_QUANTITY_RE = re.compile(
    r"(?P<label>地脚螺栓|预埋锚栓|锚栓)[^；;。\n]{0,30}?"
    r"(?P<op>不少于|至少|为|采用|[:：=])?\s*(?P<value>\d+)\s*(?:根|个|套)"
)
_BOLT_GRADE_RE = re.compile(
    r"(?:(?P<label1>高强度螺栓|高强螺栓|螺栓)[^；;。\n]{0,30}?"
    r"(?P<value1>\d+(?:\.\d+)?\s*S)\b|"
    r"(?P<value2>\d+(?:\.\d+)?\s*S)\s*(?P<label2>高强度螺栓|高强螺栓|螺栓))",
    re.IGNORECASE,
)
_BOLT_DIAMETER_RE = re.compile(
    r"(?P<label>高强度螺栓|高强螺栓|普通螺栓|螺栓)[^；;。\n]{0,20}?"
    r"(?:直径|规格)?\s*(?:为|采用|[:：=])?\s*M\s*(?P<value>\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_WELD_GRADE_RE = re.compile(
    r"焊缝(?:质量)?等级\s*(?:应为|应采用|为|采用|[:：=])?\s*(?P<value>[一二三123]级)"
)
_WELD_TYPE_RE = re.compile(r"(?P<value>全熔透焊缝|部分熔透焊缝|角焊缝|对接焊缝|坡口焊缝?)")
_WELD_SIZE_RE = re.compile(
    r"(?:焊脚尺寸|焊缝高度|hf)\s*(?:为|取|[:：=])?\s*"
    r"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>mm|㎜)?",
    re.IGNORECASE,
)
_CONNECTION_RE = re.compile(
    r"(?:连接方式\s*(?:为|采用|[:：=])?\s*|采用\s*)"
    r"(?:\d+(?:\.\d+)?\s*S\s*)?"
    r"(?P<value>高强度?螺栓(?:\s*M\s*\d+)?连接|普通螺栓连接|"
    r"栓焊连接|焊接连接|螺栓连接|焊接)"
)
_SPAN_RE = re.compile(
    r"(?P<label>吊车梁|吊车桁架|钢梁|钢桁架)[^；;。\n]{0,30}?"
    r"跨度\s*(?:为|取|[:：=])?\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>m|mm|㎜)"
)
_ELEVATION_RE = re.compile(
    r"(?P<label>吊车梁|钢梁|牛腿|梁)(?P<part>顶|底|中心)?标高\s*"
    r"(?:为|取|[:：=])?\s*(?P<value>[+＋\-−]?\d+(?:\.\d+)?)\s*(?P<unit>m|mm|㎜)?"
)
_CRANE_CAPACITY_RE = re.compile(
    r"(?:吊车|起重机)(?:额定)?起重量\s*(?:为|取|[:：=])?\s*"
    r"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>t|吨|kN)"
)
_CRANE_CLASS_RE = re.compile(
    r"(?:吊车|起重机)?工作级别\s*(?:为|取|[:：=])?\s*(?P<value>A[1-8])\b",
    re.IGNORECASE,
)
_WHEEL_LOAD_RE = re.compile(
    r"(?P<property>最大轮压|最小轮压|轮压)\s*(?:为|取|[:：=])?\s*"
    r"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>kN|KN|kn)"
)
_QUANTITY_FIELD_RE = re.compile(r"(?:数量|件数)\s*[:：=]\s*(?P<value>\d+(?:\.\d+)?)")
_REFERENCE_RE = re.compile(
    r"(?P<label>吊车梁|吊车桁架|钢梁|钢柱|牛腿|节点板|地脚螺栓|锚栓)"
    r"[^；;。\n]{0,24}?(?:详见|参见|见)\s*(?P<value>[^；;。\n]{1,80})"
)


@dataclass(frozen=True)
class _SubjectHit:
    label: str
    object_class: str
    mark: str | None
    start: int
    end: int


def extract_steel_industrial_candidates(payload: Any) -> list[dict[str, Any]]:
    """Extract steel/industrial candidates from notes and material schedules."""

    candidates: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for fragment in iter_source_fragments(payload):
        for local_fragment in iter_local_fragments(fragment):
            for candidate in _extract_fragment(local_fragment):
                key = (
                    candidate["subject"].get("object_class"),
                    candidate["subject"].get("object_mark"),
                    candidate["property"],
                    candidate["operator"],
                    repr(candidate["value"]),
                    tuple(candidate["source"].get("source_refs") or ()),
                    tuple((candidate["source"].get("locator") or {}).get("local_char_span") or ()),
                )
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(candidate)
    return candidates


def extract_steel_industrial_with_coverage(payload: Any) -> dict[str, Any]:
    fragments = list(iter_source_fragments(payload))
    candidates = extract_steel_industrial_candidates(payload)
    refs = [
        ref
        for item in candidates
        for ref in (item.get("source") or {}).get("source_refs") or ()
    ]
    coverage = make_coverage(
        EXTRACTOR_ID,
        status="partial" if fragments else "unparsed",
        object_classes=tuple(dict.fromkeys(_object_class(token) for token in _SUBJECT_TERMS)),
        parameter_families=(
            "steel_material",
            "steel_section",
            "plate",
            "anchor_bolt",
            "bolt",
            "weld",
            "connection",
            "industrial_crane",
        ),
        candidate_count=len(candidates),
        unresolved_count=sum(bool(item.get("unresolved")) for item in candidates),
        evidence_refs=refs,
        notes=(
            "deterministic_text_and_recovered_material_schedule_pass",
            "partial_does_not_authorize_absence_findings",
        ),
    )
    return {"candidates": candidates, "coverage": coverage}


def _extract_fragment(fragment: SourceFragment) -> Iterable[dict[str, Any]]:
    text = fragment.text
    subjects = _subject_hits(text)
    table_subject = _table_subject(text)
    if table_subject is not None:
        subjects = [table_subject, *subjects]
    if not subjects and not _has_industrial_context(text):
        return
    conditions = conditions_from_text(text)
    modality = modality_from_text(text)

    yield from _steel_grade_candidates(
        fragment,
        text,
        subjects,
        conditions,
        modality,
    )

    for match in _SECTION_RE.finditer(text):
        subject = _subject_for_position(subjects, match.start())
        if subject is None:
            continue
        value = re.sub(r"\s+", "", match.group("value"))
        value = re.sub(r"[xX＊*]", "×", value)
        yield _candidate(
            fragment,
            subject,
            "section",
            "eq",
            value,
            None,
            text,
            conditions,
            modality,
            0.96,
            "steel.section",
        )

    for regex in (_PLATE_THICKNESS_RE, _PLATE_THICKNESS_ALT_RE):
        for match in regex.finditer(text):
            doubts = _plate_thickness_doubts(text, match)
            if doubts is None:
                continue
            subject = _explicit_subject(match.group("label"), text, match.start(), subjects)
            yield _candidate(
                fragment,
                subject,
                "plate_thickness",
                "eq",
                normalized_number(match.group("value")),
                normalized_unit(match.group("unit") or "mm"),
                text,
                conditions,
                modality,
                0.96,
                "steel.plate_thickness",
                unresolved=doubts,
            )

    for match in _ANCHOR_DIAMETER_RE.finditer(text):
        label = match.group("label1") or match.group("label2")
        value = match.group("value1") or match.group("value2")
        subject = _explicit_subject(label, text, match.start(), subjects)
        yield _candidate(
            fragment,
            subject,
            "nominal_diameter",
            "eq",
            normalized_number(value),
            "mm",
            text,
            conditions,
            modality,
            0.98,
            "steel.anchor_diameter",
        )

    for match in _ANCHOR_QUANTITY_RE.finditer(text):
        subject = _explicit_subject(match.group("label"), text, match.start(), subjects)
        yield _candidate(
            fragment,
            subject,
            "quantity",
            operator_from_token(match.group("op")),
            normalized_number(match.group("value")),
            "count",
            text,
            conditions,
            modality,
            0.94,
            "steel.anchor_quantity",
        )

    for match in _BOLT_GRADE_RE.finditer(text):
        label = match.group("label1") or match.group("label2")
        value = match.group("value1") or match.group("value2")
        subject = _explicit_subject(label, text, match.start(), subjects)
        yield _candidate(
            fragment,
            subject,
            "bolt_performance_grade",
            "eq",
            re.sub(r"\s+", "", value).upper(),
            None,
            text,
            conditions,
            modality,
            0.97,
            "steel.bolt_grade",
        )

    for match in _BOLT_DIAMETER_RE.finditer(text):
        subject = _explicit_subject(match.group("label"), text, match.start(), subjects)
        yield _candidate(
            fragment,
            subject,
            "nominal_diameter",
            "eq",
            normalized_number(match.group("value")),
            "mm",
            text,
            conditions,
            modality,
            0.97,
            "steel.bolt_diameter",
        )

    for match in _WELD_GRADE_RE.finditer(text):
        subject = _subject_for_position(subjects, match.start()) or _generic_connection_subject()
        yield _candidate(
            fragment,
            subject,
            "weld_quality_grade",
            "eq",
            match.group("value"),
            None,
            text,
            conditions,
            modality,
            0.96,
            "steel.weld_grade",
        )

    for match in _WELD_TYPE_RE.finditer(text):
        subject = _subject_for_position(subjects, match.start()) or _generic_connection_subject()
        yield _candidate(
            fragment,
            subject,
            "weld_type",
            "eq",
            match.group("value"),
            None,
            text,
            conditions,
            modality,
            0.92,
            "steel.weld_type",
        )

    for match in _WELD_SIZE_RE.finditer(text):
        subject = _subject_for_position(subjects, match.start()) or _generic_connection_subject()
        unit = normalized_unit(match.group("unit") or "mm")
        yield _candidate(
            fragment,
            subject,
            "weld_size",
            "eq",
            normalized_number(match.group("value")),
            unit,
            text,
            conditions,
            modality,
            0.95,
            "steel.weld_size",
        )

    for match in _CONNECTION_RE.finditer(text):
        subject = _subject_for_position(subjects, match.start()) or _generic_connection_subject()
        method = re.sub(r"\s*M\s*\d+", "", match.group("value"))
        yield _candidate(
            fragment,
            subject,
            "connection_method",
            "eq",
            method,
            None,
            text,
            conditions,
            modality,
            0.91,
            "steel.connection_method",
        )

    for match in _SPAN_RE.finditer(text):
        subject = _explicit_subject(match.group("label"), text, match.start(), subjects)
        yield _candidate(
            fragment,
            subject,
            "span",
            "eq",
            normalized_number(match.group("value")),
            normalized_unit(match.group("unit")),
            text,
            conditions,
            modality,
            0.97,
            "industrial.member_span",
        )

    for match in _ELEVATION_RE.finditer(text):
        if match.group("label") == "梁":
            subject = _subject_for_position(subjects, match.start())
            if subject is None:
                continue
        else:
            subject = _explicit_subject(match.group("label"), text, match.start(), subjects)
        part = match.group("part") or ""
        property_name = {"顶": "top_elevation", "底": "bottom_elevation", "中心": "center_elevation"}.get(
            part, "elevation"
        )
        yield _candidate(
            fragment,
            subject,
            property_name,
            "eq",
            _signed_number(match.group("value")),
            normalized_unit(match.group("unit") or "m"),
            text,
            conditions,
            modality,
            0.97,
            "industrial.member_elevation",
        )

    for match in _CRANE_CAPACITY_RE.finditer(text):
        yield _candidate(
            fragment,
            _crane_system_subject(),
            "rated_lifting_capacity",
            "eq",
            normalized_number(match.group("value")),
            _capacity_unit(match.group("unit")),
            text,
            conditions,
            modality,
            0.97,
            "industrial.crane_capacity",
        )

    for match in _CRANE_CLASS_RE.finditer(text):
        yield _candidate(
            fragment,
            _crane_system_subject(),
            "work_class",
            "eq",
            match.group("value").upper(),
            None,
            text,
            conditions,
            modality,
            0.97,
            "industrial.crane_work_class",
        )

    for match in _WHEEL_LOAD_RE.finditer(text):
        property_name = {
            "最大轮压": "maximum_wheel_load",
            "最小轮压": "minimum_wheel_load",
            "轮压": "wheel_load",
        }[match.group("property")]
        yield _candidate(
            fragment,
            _crane_system_subject(),
            property_name,
            "eq",
            normalized_number(match.group("value")),
            normalized_unit(match.group("unit")),
            text,
            conditions,
            modality,
            0.96,
            "industrial.crane_wheel_load",
        )

    for match in _QUANTITY_FIELD_RE.finditer(text):
        subject = _subject_for_position(subjects, match.start())
        if subject is None:
            continue
        yield _candidate(
            fragment,
            subject,
            "quantity",
            "eq",
            normalized_number(match.group("value")),
            "count",
            text,
            conditions,
            modality,
            0.92,
            "steel.material_schedule_quantity",
        )

    for match in _REFERENCE_RE.finditer(text):
        subject = _explicit_subject(match.group("label"), text, match.start(), subjects)
        yield _candidate(
            fragment,
            subject,
            "detail_reference",
            "reference",
            match.group("value").strip(" ，,"),
            None,
            text,
            conditions,
            "referenced",
            0.88,
            "steel.detail_reference",
            unresolved=_reference_doubts(text, match),
        )


def _plate_thickness_doubts(text: str, match: re.Match[str]) -> tuple[str, ...] | None:
    """``None`` when the thickness belongs to concrete work, else why it stays undecidable."""

    if _CONCRETE_CONTEXT_RE.search(text[match.end("label") : match.start("value")]):
        return None
    if match.group("label") != "底板":
        return ()
    start = max(text.rfind(mark, 0, match.start()) for mark in "；;。\n") + 1
    ends = [position for position in (text.find(mark, match.end()) for mark in "；;。\n") if position >= 0]
    clause = text[start : min(ends, default=len(text))]
    concrete = _CONCRETE_CONTEXT_RE.search(text[start : match.start()])
    steel = _STEEL_CONTEXT_RE.search(clause)
    if concrete and not steel:
        return None
    if steel and not concrete:
        return ()
    return ("subject:base_plate_not_confirmed_steel",)


def _reference_doubts(text: str, match: re.Match[str]) -> tuple[str, ...]:
    """A recovered table row reads ``header:cell``; a cell naming its own subject before 见 is not about the label."""

    between = re.sub(r"(?:详见|参见|见)\s*$", "", text[match.end("label") : match.start("value")])
    pieces = re.split(r"[:：]", between)
    if len(pieces) > 1 and pieces[-1].strip():
        return ("subject:reference_in_another_cell",)
    return ()


def _candidate(
    fragment: SourceFragment,
    subject: _SubjectHit,
    property_name: str,
    operator: str,
    value: Any,
    unit: str | None,
    text: str,
    conditions: Sequence[str],
    modality: str,
    confidence: float,
    rule_id: str,
    unresolved: Sequence[str] = (),
) -> dict[str, Any]:
    return make_p2_candidate(
        family="steel_industrial",
        fragment=fragment,
        subject_kind=subject.object_class,
        subject_label=subject.label,
        subject_identifier=subject.mark,
        property_name=property_name,
        operator=operator,
        value=value,
        unit=unit,
        scope=scope_from_text(text, component_types=(subject.label,)),
        conditions=conditions,
        modality=modality,
        confidence=confidence,
        unresolved=unresolved,
        raw_text=text,
        rule_id=rule_id,
    )


def _steel_grade_candidates(
    fragment: SourceFragment,
    text: str,
    subjects: Sequence[_SubjectHit],
    conditions: Sequence[str],
    modality: str,
) -> Iterable[dict[str, Any]]:
    matches = list(_STEEL_GRADE_RE.finditer(text))
    if not matches:
        return

    parallel_at = text.find("分别")
    if parallel_at >= 0:
        parallel_subjects = _unique_subjects(
            item for item in subjects if item.start < parallel_at
        )
        values = [match.group("value").upper().replace("－", "-") for match in matches]
        if parallel_subjects and len(parallel_subjects) == len(values):
            for subject, value in zip(parallel_subjects, values):
                yield _candidate(
                    fragment,
                    subject,
                    "steel_grade",
                    "eq",
                    value,
                    None,
                    text,
                    conditions,
                    modality,
                    0.98,
                    "steel.material_grade_parallel_order",
                )
            return
        if parallel_subjects:
            # Preserve all stated alternatives but do not fabricate a pairing
            # when the object/value cardinalities disagree.
            for subject in parallel_subjects:
                yield _candidate(
                    fragment,
                    subject,
                    "steel_grade",
                    "in",
                    values,
                    None,
                    text,
                    conditions,
                    modality,
                    0.62,
                    "steel.material_grade_parallel_unresolved",
                    unresolved=("parallel_mapping:object_value_cardinality_mismatch",),
                )
            return

    for match in matches:
        for subject in _subjects_for_position(subjects, text, match.start()):
            yield _candidate(
                fragment,
                subject,
                "steel_grade",
                "eq",
                match.group("value").upper().replace("－", "-"),
                None,
                text,
                conditions,
                modality,
                0.97,
                "steel.material_grade",
            )


def _subject_hits(text: str) -> list[_SubjectHit]:
    marks = [(match.start(), match.end(), match.group(0).upper().replace("－", "-")) for match in _MARK_RE.finditer(text)]
    result: list[_SubjectHit] = []
    for match in _SUBJECT_RE.finditer(text):
        label = match.group(0)
        nearby = [
            item
            for item in marks
            if -24 <= item[0] - match.end() <= 18 or -24 <= match.start() - item[1] <= 18
        ]
        mark = min(nearby, key=lambda item: min(abs(item[0] - match.end()), abs(match.start() - item[1])))[2] if nearby else None
        result.append(_SubjectHit(label, _object_class(label), mark, match.start(), match.end()))
    return result


def _unique_subjects(items: Iterable[_SubjectHit]) -> list[_SubjectHit]:
    result: list[_SubjectHit] = []
    seen: set[tuple[str, str | None, str]] = set()
    for item in items:
        key = (item.object_class, item.mark, item.label)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _table_subject(text: str) -> _SubjectHit | None:
    name = _table_field(text, ("名称", "构件名称", "构件类型"))
    if not name:
        return None
    label_match = _SUBJECT_RE.search(name)
    if label_match is None:
        return None
    mark = _table_field(text, ("构件编号", "编号", "构件号"))
    if mark and not _GENERIC_TABLE_MARK_RE.fullmatch(mark):
        mark = None
    label = label_match.group(0)
    return _SubjectHit(label, _object_class(label), mark, 0, max(1, len(name)))


def _table_field(text: str, names: Sequence[str]) -> str | None:
    keys = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
    match = re.search(rf"(?:{keys})\s*[:：=]\s*([^；;。\n]+)", text)
    return match.group(1).strip() if match else None


def _subjects_for_position(
    subjects: Sequence[_SubjectHit], text: str, position: int
) -> list[_SubjectHit]:
    before = [item for item in subjects if item.start <= position]
    if not before:
        after = [item for item in subjects if item.start > position and item.start - position <= 35]
        return after[:1]
    nearest = max(before, key=lambda item: item.start)
    clause_start = max(text.rfind("；", 0, position), text.rfind("。", 0, position), text.rfind("\n", 0, position)) + 1
    in_clause = [item for item in before if item.start >= clause_start]
    prefix = text[clause_start:position]
    if ("均" in prefix or "分别" in prefix) and len(in_clause) > 1:
        return list(dict.fromkeys(in_clause))
    return [nearest]


def _subject_for_position(subjects: Sequence[_SubjectHit], position: int) -> _SubjectHit | None:
    found = [item for item in subjects if item.start <= position]
    if found:
        return max(found, key=lambda item: item.start)
    after = [item for item in subjects if item.start > position and item.start - position <= 35]
    return after[0] if after else None


def _explicit_subject(
    label: str,
    text: str,
    position: int,
    subjects: Sequence[_SubjectHit],
) -> _SubjectHit:
    exact = [item for item in subjects if item.label == label and abs(item.start - position) <= 40]
    if exact:
        return min(exact, key=lambda item: abs(item.start - position))
    nearby_mark = None
    for match in _MARK_RE.finditer(text[max(0, position - 24) : position + 50]):
        nearby_mark = match.group(0).upper().replace("－", "-")
        break
    return _SubjectHit(label, _object_class(label), nearby_mark, position, position + len(label))


def _generic_connection_subject() -> _SubjectHit:
    return _SubjectHit("钢结构连接", "steel_connection", None, 0, 0)


def _crane_system_subject() -> _SubjectHit:
    return _SubjectHit("吊车系统", "crane_system", None, 0, 0)


def _object_class(label: str) -> str:
    if label == "吊车梁":
        return "crane_girder"
    if label == "吊车桁架":
        return "crane_truss"
    if label == "牛腿":
        return "bracket"
    if label == "钢梁":
        return "steel_beam"
    if label == "钢柱":
        return "steel_column"
    if label in {"钢桁架"}:
        return "steel_truss"
    if label in {"钢框架"}:
        return "steel_frame"
    if label in {"钢支撑"}:
        return "steel_brace"
    if label in {"节点板", "连接板", "加劲板", "端板", "柱脚底板", "底板"}:
        return "steel_plate"
    if label in {"地脚螺栓", "预埋锚栓", "锚栓"}:
        return "anchor_bolt"
    if "螺栓" in label:
        return "bolt"
    return "steel_member"


def _has_industrial_context(text: str) -> bool:
    return bool(re.search(r"吊车|起重机|工作级别|轮压|钢结构|焊缝|高强度?螺栓", text))


def _capacity_unit(value: str) -> str:
    return "t" if value in {"t", "吨"} else normalized_unit(value) or value


def _signed_number(value: str) -> int | float:
    token = value.replace("＋", "+").replace("−", "-")
    return normalized_number(token)


__all__ = [
    "EXTRACTOR_ID",
    "MANIFEST",
    "extract_steel_industrial_candidates",
    "extract_steel_industrial_with_coverage",
]
