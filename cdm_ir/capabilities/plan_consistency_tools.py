"""``plan.consistency_scan``: where a plan disagrees with itself, as candidates, never verdicts.

The plan is read from the inbox (no Ground, no model) and scanned by
``cdm_ir.plan.consistency``. Each candidate is a Chinese statement plus the
plan's own words, paragraph_id and section, so the agent reads the original with
plan.read before it records anything with review.findings.record.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from jsonschema import Draft202012Validator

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
from cdm_ir.capabilities.review_findings_tools import schema_error
from cdm_ir.plan.consistency import (
    KIND_GRADES,
    KIND_MAGNITUDE,
    KIND_MATERIAL,
    KIND_OVERVIEW,
    KIND_PLACEHOLDER,
    KIND_TOTAL,
    KIND_VALUES,
    KINDS,
    abridged,
    scan_plan_consistency,
)
from cdm_ir.plan.headings import compact_text
from cdm_ir.plan.inbox import parse_inbox_document_cached


CONSISTENCY_ID = "plan.consistency_scan"
CANDIDATE_LIMIT = 30
RESPONSE_BUDGET = INLINE_BUDGET - 2_000  # room for the runtime's own warnings
SECTION_MAX = 80
TOPIC_MAX = 20

PLAN_CONSISTENCY_INPUT: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["inbox_entry_id"],
    "properties": {
        "inbox_entry_id": {
            "type": "string", "minLength": 1, "maxLength": 200,
            "description": "方案的 inbox_entry_id",
        },
        "section": {
            "type": "string", "minLength": 1, "maxLength": SECTION_MAX,
            "description": "只看涉及这一章（含下级章节）的候选：章节号如 7.7，或章节标题",
        },
        "topic": {
            "type": "string", "minLength": 1, "maxLength": TOPIC_MAX,
            "description": "只看说明里含这个词的候选，如“温度”“合计”“地名”（不搜原文引文）",
        },
    },
}
CONSISTENCY_DATA_PROPERTIES: dict[str, Any] = {
    "inbox_entry_id": {"type": "string"},
    "candidates": {"type": "array"},
    "coverage": {"type": "object"},
    "scope": {"type": "object"},
}
_VALIDATOR = Draft202012Validator(PLAN_CONSISTENCY_INPUT)
_SHORT_KIND = {
    KIND_VALUES: "参数多值",
    KIND_TOTAL: "合计不符",
    KIND_PLACEHOLDER: "占位名称",
    KIND_OVERVIEW: "与概况不符",
    KIND_MAGNITUDE: "数值存疑",
    KIND_MATERIAL: "材料表不符",
    KIND_GRADES: "新旧写法",
}
NOT_COMPARED = (
    "只比较同一对象、同一工况、同一条件下同类限值（下限对下限）的数值；"
    "条件里有数值门槛或做法的（如“当气温高于25°C时”“采用综合蓄热法时”）各算一种情况，"
    "限定不同的（泵送与非泵送、加密区与非加密区、楼层或±0.000以上以下、掺外加剂、钢筋直径）也各算一种情况；"
    "“当…时”等条件里的数值、引述规范的句子（规范规定…、按《…》规定…）里的数值、…倍和 10d 等相对值不比较。"
    "没写单位的限值只在有比较词时读：温度、角度、百分率按其唯一单位读，长度、时间、压力要原文写明单位，"
    "否则标“需复核”。表格里的参数值只与正文比较，表格之间不比较，句子式的表格单元格不读。"
    "表格合计不计“其中”行，单机功率、单价等单项列不复算。"
    "单位量纲只查力矩、力、强度/应力、电流、电压、功率，压力、荷载、承载力可用多种单位，不查。"
    "材料表只认工程概况或材料章节里的表和行，只查钢筋牌号（含Ⅰ级钢筋等旧称）、焊条型号和掺用的外加剂；"
    "方案没有材料表时不查，混凝土强度等级不与材料表比对。"
    "编制依据一章和书名号内的文字不查用语、地名与材料，“周边”“已建”等描述周边环境的用语、"
    "“适用于…”等泛泛的说法和材料产地也不查。"
    "新旧写法只查机械连接接头（Ⅰ级与A级）、钢筋牌号与同类旧称、混凝土/砂浆/水泥的强度等级与标号、"
    "抗渗等级P与S、钢材Q235/Q345与A3/16Mn；紧挨着并列说明的（如“HRB400(原Ⅲ级钢)”“强度等级或标号”）不算混用，"
    "焊接接头、编制依据一章和引述规范的句子不查。"
)
NEXT_HINTS = [
    {"tool": "plan.read", "why": "按候选的 section_path 读原文，确认是同一对象、同一工况后再下结论"},
    {"tool": "review.findings.record", "why": "确认属实的记为方案内部问题，plan_anchor 用候选的 paragraph_id 与 quote"},
]


def plan_consistency_scan_spec() -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=CONSISTENCY_ID,
        version="1.0.0",
        category="deterministic_compute",
        discipline="common",
        purpose=(
            "扫描一份方案的内部一致性，只给候选不下结论：同一参数（同一对象、同一工况）在不同段落或正文与表格里写了不同数值，"
            "表格合计与分项相加不符，“某工程”“XX”等占位名称，与方案自身工程概况不符的用语（用途、层数、地名），"
            "钢筋露出或锚固长度超过直径 100 倍、物理量单位的量纲写错（如扭矩写 N/m）、正文用到的钢筋牌号、焊条、外加剂不在方案自己的材料表里，"
            "同一对象的等级或牌号新旧两套写法并用（如接头Ⅰ级与A级、HRB400与Ⅲ级钢筋、强度等级与标号）；每条带原文、paragraph_id 与章节；"
            f"section 只看一章，topic 只看相关候选；最多返回 {CANDIDATE_LIMIT} 条"
        ),
        input_schema=PLAN_CONSISTENCY_INPUT,
        output_schema=envelope_output_schema(CONSISTENCY_DATA_PROPERTIES),
        scopes=tuple(sorted(SCOPE_FIELDS)),
        prerequisites=(),
        consumes=("inbox_reference",),
        emits=(),
        read_only=True,
        deterministic=True,
        idempotent=True,
        concurrency_safe=True,
        risk="low",
        timeout_seconds=30,
        validators=("input_schema", "output_schema"),
        invalidation=("inbox_reference",),
        failure_modes=("invalid_input", "not_found", "precondition_missing"),
        evidence_requirements=("permission_header", "scope"),
        derivation_outputs=("none",),
        result_size_policy=page_policy(CANDIDATE_LIMIT),
    )


def make_plan_consistency_executor(plan_inbox: Any | None = None) -> Callable[..., dict[str, Any]]:
    def execute_plan_consistency_scan(parameters: Mapping[str, Any], context: Any) -> dict[str, Any]:
        invalid = schema_error(CONSISTENCY_ID, _VALIDATOR, parameters)
        if invalid is not None:
            return invalid
        if plan_inbox is None:
            return wrap_error(
                CONSISTENCY_ID, "precondition_missing", "资料收件箱不可用：工程运行目录未就绪。",
            )
        entry_id = str(parameters.get("inbox_entry_id") or "").strip()
        document = plan_inbox.get_document(entry_id)
        if document is None:
            return wrap_error(
                CONSISTENCY_ID, "not_found", f"未知 inbox_entry_id：{entry_id}。",
                recovery_hint="先用 ui.catalog.documents 或 plan.list 取得 inbox_entry_id。",
            )
        try:
            parsed = parse_inbox_document_cached(document)
        except Exception as error:
            return wrap_error(
                CONSISTENCY_ID, "precondition_missing", "方案原文无法解析。",
                details={"reason": type(error).__name__},
            )
        scope: dict[str, Any] = {}
        section_paths = None
        section = str(parameters.get("section") or "").strip()
        if section:
            path = _section_path_of(parsed, section)
            found = next((item for item in parsed.sections if item.path == path), None)
            if found is None:
                return wrap_error(
                    CONSISTENCY_ID, "not_found", f"方案中没有章节“{section}”。",
                    recovery_hint="先用 plan.sections 查看章节号，再传 section（如 7.7）。",
                )
            section_paths = _section_scope(parsed, path)
            scope.update(section_path=path, section=found.label or found.title)
        topic = str(parameters.get("topic") or "").strip()
        if topic:
            scope["topic"] = topic
        scan = scan_plan_consistency(parsed, section_paths=section_paths)
        candidates = [item for item in scan.candidates if not topic or _mentions(item, topic)]
        title = document.title or parsed.title or document.original_name
        where = f"“{scope['section']}”部分" if scope.get("section") else ""
        coverage = {**scan.coverage, "not_compared": NOT_COMPARED}
        tally: dict[str, int] = {}
        for item in candidates:
            tally[item["kind"]] = tally.get(item["kind"], 0) + 1
        breakdown = "、".join(f"{_SHORT_KIND[kind]} {tally[kind]}" for kind in KINDS if kind in tally)

        def build(count: int) -> dict[str, Any]:
            shown = candidates[:count]
            truncated = len(candidates) > len(shown)
            data: dict[str, Any] = {"inbox_entry_id": entry_id, "candidates": shown, "coverage": coverage}
            if scope:
                data["scope"] = scope
            warnings = _warnings(
                parsed, len(candidates), len(shown) if truncated else None,
                sum(1 for item in shown if abridged(item)),
            )
            if not shown:
                return wrap_empty(
                    CONSISTENCY_ID,
                    f"《{title}》{where}没有扫出候选；只说明这几类规则未命中，不代表方案内部一致。",
                    data,
                    warnings=warnings,
                    next_hints=[NEXT_HINTS[0]],
                )
            wrap = wrap_truncated if truncated else wrap_ok
            return wrap(
                CONSISTENCY_ID,
                f"《{title}》{where}扫出 {len(candidates)} 条候选（{breakdown}），均需读原文确认。",
                data,
                counts=empty_counts(total=len(candidates), returned=len(shown), truncated=truncated),
                warnings=warnings,
                next_hints=NEXT_HINTS,
            )

        count = min(CANDIDATE_LIMIT, len(candidates))
        envelope = build(count)
        while count > 1 and host_rendered_bytes(envelope) > RESPONSE_BUDGET:
            count -= 1
            envelope = build(count)
        return envelope

    execute_plan_consistency_scan.capability_id = CONSISTENCY_ID
    execute_plan_consistency_scan.enabled = True
    execute_plan_consistency_scan.read_only = True
    execute_plan_consistency_scan.deterministic = True
    return execute_plan_consistency_scan


def _mentions(candidate: Mapping[str, Any], topic: str) -> bool:
    """Whether the candidate's own description names the topic; quotes are the plan's words and are not searched."""

    parts = [
        str(candidate.get(key) or "")
        for key in (
            "kind", "statement", "parameter", "object", "condition", "when", "column", "word", "text", "quantity", "material",
        )
    ]
    parts.extend(str(value.get("value") or "") for value in candidate.get("values") or ())
    return compact_text(topic) in compact_text("\n".join(parts))


def _warnings(parsed: Any, total: int, returned: int | None, abridged_count: int) -> list[str]:
    warnings: list[str] = []
    if getattr(parsed, "parse_status", "ok") != "ok":
        warnings.append("方案原文没有完整读出，只扫描了读出的部分。")
    pictures = sum(int(getattr(item, "count", 0) or 0) for item in getattr(parsed, "media", None) or ())
    if pictures:
        warnings.append(f"方案中有 {pictures} 处图片；图片里的表格和文字不在扫描范围内，图片转写也不扫描。")
    if returned is not None:
        warnings.append(f"候选共 {total} 条，只返回前 {returned} 条；用 section 或 topic 缩小范围看其余候选。")
    if abridged_count:
        warnings.append(
            f"有 {abridged_count} 条候选的取值、位置或表格分项较多，只列出一部分，说明里写了未列出的数目；"
            "需要全部时用 plan.read 读原文。"
        )
    return warnings


def executors(*, plan_inbox: Any | None = None) -> dict[str, Callable[..., dict[str, Any]]]:
    return {CONSISTENCY_ID: make_plan_consistency_executor(plan_inbox)}


__all__ = [
    "CANDIDATE_LIMIT",
    "CONSISTENCY_ID",
    "PLAN_CONSISTENCY_INPUT",
    "executors",
    "make_plan_consistency_executor",
    "plan_consistency_scan_spec",
]
