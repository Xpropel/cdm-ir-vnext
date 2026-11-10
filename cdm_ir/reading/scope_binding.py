"""通道A（文字语义通道）S2+ 条款作用域绑定：bind_scope_to_objects。

分层理解的第三层（是什么→说了什么→约束谁，见 docs/discuss.md 5.4）。
输入是 notes_rules.json 中已校验（state=validated）的条款规则，LLM 任务
把每条规则的适用范围翻译成结构化作用域表达式（subject_kinds/storey_scope/
location_text/exceptions/requirement_kind/value_text），由代码做确定性
对象匹配——LLM 不直接改数据。

防伪护栏：
- subject_terms 中每个映射依据词必须逐字出现在规则原文中
  （语义映射如"梁板"→beam+slab 允许，但依据词本身必须可回查）；
- value_text / exceptions / location_text / storey_scope 必须是原文片段；
- 两次采样在 (subject_kinds, requirement_kind) 上一致才进入绑定，
  不一致如实标 samples_disagree 不绑定。

效力层级（docs/discuss.md 7.6 决策3）：具体标注压倒通用说明。
当规则值与同对象已有的具体标注断言（如柱表 C30）冲突时，规则绑定标
``overridden_by_specific`` 并引用压倒它的具体断言 ID；具体断言不动；
无冲突正常落 ``rule_applies``。

产物 scope_bindings.json（接入 pipeline 后由协奏器落 knowledge/，
断言发射见 cdm_ir/assertions/builder.py::_emit_scope_binding_assertions）。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.llm import LLMProvider
from cdm_ir.llm.task_runner import (
    LLMTaskRunner,
    TaskBatch,
    build_prompt_envelope,
    enum_supported,
    merge_attempt_maps,
)

from .common import (
    compact_text,
    digest,
    normalise_text,
    read_jsonl,
    text_supported_by_texts,
    write_json,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]

SCOPE_BINDING_TASK = "bind_scope_to_objects"
SCOPE_BINDINGS_FILENAME = "scope_bindings.json"

BATCH_SIZE = 19
SAMPLING_ATTEMPTS = 2

SUBJECT_KIND_ENUM = (
    "column",
    "beam",
    "slab",
    "wall",
    "pile",
    "pile_cap",
    "stair",
    "foundation",
    "basement_wall",
    "all",
)
REQUIREMENT_KIND_ENUM = (
    "material_grade",
    "cover",
    "rebar",
    "anchorage_lap",
    "construction",
    "durability",
    "detailing",
    "load",
    "elevation_datum",
    "other",
)

# "all" 作用域的依据词：原文必须出现其一。有具体 subject_terms 时
# 「all」只表示该种类的全部实例，不表示绑上全部 element_class。
ALL_SCOPE_MARKER_RE = re.compile(r"本工程|所有|全部|均应|均为|均采用|均须|各个|各层")

# 作用域表达式构件类型 → L5 对象 element_class 的确定性映射。
SUBJECT_KIND_TO_ELEMENT_CLASSES: dict[str, tuple[str, ...]] = {
    "column": ("column",),
    "beam": ("beam",),
    "slab": ("slab",),
    "wall": ("wall",),
    "pile": ("pile",),
    "pile_cap": ("pile_cap_foundation",),
    "stair": ("stair",),
    "foundation": ("pile", "pile_cap_foundation"),
    "basement_wall": ("basement_wall",),
}

CONCRETE_GRADE_RE = re.compile(r"C\d{2,3}")
MATERIAL_ASSERTION_PREDICATES = {"material", "material.concrete_strength_grade"}


def bind_scope_to_objects(
    *,
    notes_rules_path: str | Path,
    assertions_dir: str | Path,
    output_dir: str | Path,
    use_llm: bool,
    workspace: str | Path = PROJECT_ROOT,
    batch_size: int = BATCH_SIZE,
    sampling_attempts: int = SAMPLING_ATTEMPTS,
) -> dict[str, Any]:
    """已校验条款 → LLM 作用域表达式 → 确定性对象匹配 + 效力层级裁决。"""

    rules = _load_validated_rules(Path(notes_rules_path).expanduser().resolve())
    objects = _load_bindable_objects(Path(assertions_dir).expanduser().resolve())
    specific_assertions = _load_specific_material_assertions(
        Path(assertions_dir).expanduser().resolve()
    )

    batches = [
        rules[index : index + batch_size]
        for index in range(0, len(rules), batch_size)
    ]
    llm_calls: list[dict[str, Any]] = []
    sample_sets: list[dict[str, dict[str, Any]]] = []
    if use_llm and batches:
        runner = LLMTaskRunner(
            LLMProvider(workspace=workspace),
            task=SCOPE_BINDING_TASK,
            sampling_attempts=sampling_attempts,
        )
        task_batches = [
            TaskBatch(
                index=batch_index,
                items=tuple(batch),
                prompt=_build_prompt(batch, batch_index),
            )
            for batch_index, batch in enumerate(batches)
        ]
        expressions_by_attempt: dict[int, dict[str, dict[str, Any]]] = {
            attempt: {} for attempt in range(sampling_attempts)
        }
        for outcome in runner.run(task_batches, order="attempt_major"):
            if not outcome.ok:
                llm_calls.append(
                    runner.call_record(outcome, include_attempt=True)
                )
                continue
            validated = _validated_expressions(
                outcome.decoded(),
                batch=outcome.batch.items,
            )
            expressions_by_attempt[outcome.sample_index].update(validated)
            llm_calls.append(
                runner.call_record(
                    outcome,
                    include_attempt=True,
                    rule_count=len(outcome.batch.items),
                    validated_expression_count=sum(
                        1
                        for item in validated.values()
                        if item["state"] == "validated"
                    ),
                )
            )
        sample_sets = [
            expressions_by_attempt[attempt]
            for attempt in range(sampling_attempts)
        ]

    # 合并策略按任务语义注入（subject_kinds 一致性），框架不内置。
    merged = merge_attempt_maps(
        sample_sets,
        keys=[str(rule["rule_id"]) for rule in rules],
        merge=lambda rule_id, samples: _merge_rule_samples(
            samples, total_attempts=len(sample_sets)
        ),
    )
    bound_rules = [
        _bind_rule(rule, merged.get(rule["rule_id"]), objects, specific_assertions)
        for rule in rules
    ]

    stats = _binding_stats(bound_rules)
    result = {
        "schema_version": "0.1.0",
        "object_type": "ScopeBindingSet",
        "task": SCOPE_BINDING_TASK,
        "status": (
            "completed"
            if use_llm and batches
            else ("not_requested" if not use_llm else "no_validated_rules")
        ),
        "sampling_attempts": len(sample_sets),
        "batch_size": batch_size,
        "llm_call_count": len(llm_calls),
        "llm_calls": llm_calls,
        "bindable_object_count": len(objects),
        "bindable_object_classes": _class_counts(objects),
        "rule_count": len(rules),
        "stats": stats,
        "rules": bound_rules,
    }
    write_json(
        Path(output_dir).expanduser().resolve() / SCOPE_BINDINGS_FILENAME,
        result,
    )
    return result


def _load_validated_rules(path: Path) -> list[dict[str, Any]]:
    record = json.loads(path.read_text(encoding="utf-8"))
    return [
        dict(rule)
        for rule in record.get("rules") or []
        if rule.get("state") == "validated"
    ]


def _load_bindable_objects(assertions_dir: Path) -> list[dict[str, Any]]:
    """从 L5 断言图确定性收集可绑定对象（element_class 已判定的构件组）。"""

    objects: dict[str, dict[str, Any]] = {}
    extras: list[dict[str, Any]] = []
    for record in read_jsonl(assertions_dir / "assertions.jsonl"):
        predicate = record.get("predicate")
        subject_ref = str(record.get("subject_ref") or "")
        if predicate == "element_class":
            element_class = str(record.get("value") or "")
            if not subject_ref or not element_class:
                continue
            objects[subject_ref] = {
                "object_id": subject_ref,
                "element_class": element_class,
                "element_class_assertion_id": str(record.get("assertion_id") or ""),
                "level_scope": None,
                "grid_location": None,
                "member_mark": None,
            }
            continue
        if predicate in {"level_scope", "grid_location", "member_mark"}:
            extras.append(record)
    for record in extras:
        subject_ref = str(record.get("subject_ref") or "")
        target = objects.get(subject_ref)
        if target is None:
            continue
        target[str(record.get("predicate"))] = record.get("value")
    return sorted(objects.values(), key=lambda item: item["object_id"])


def _load_specific_material_assertions(
    assertions_dir: Path,
) -> dict[str, list[dict[str, Any]]]:
    """对象 → 具体标注侧的材料等级断言（效力层级的'具体'一侧）。"""

    by_subject: dict[str, list[dict[str, Any]]] = {}
    for record in read_jsonl(assertions_dir / "assertions.jsonl"):
        if record.get("predicate") not in MATERIAL_ASSERTION_PREDICATES:
            continue
        value = record.get("value")
        grade = None
        if isinstance(value, Mapping):
            grade = value.get("strength_grade")
        if not grade:
            continue
        by_subject.setdefault(str(record.get("subject_ref") or ""), []).append(
            {
                "assertion_id": str(record.get("assertion_id") or ""),
                "predicate": str(record.get("predicate") or ""),
                "strength_grade": str(grade),
                "basis": str(record.get("basis") or ""),
            }
        )
    return by_subject


def _build_prompt(
    batch: Sequence[Mapping[str, Any]],
    batch_index: int,
) -> str:
    prompt_input = {
        "task": SCOPE_BINDING_TASK,
        "batch": batch_index,
        "instructions": [
            "输入是结构设计总说明中已结构化的条款规则（含原文 source_text）。",
            "任务：把每条规则的适用范围翻译成结构化作用域表达式，供代码做确定性构件匹配。",
            "为每条规则输出一个 proposal：field=该规则的 rule_id，value_json 为 JSON 编码字符串：",
            "{\"subject_kinds\": [构件类型枚举值列表], "
            "\"subject_terms\": [{\"term\": \"原文中的构件词\", \"kinds\": [该词映射到的枚举值]}], "
            "\"storey_scope\": \"楼层/竖向范围原文片段或null\", "
            "\"location_text\": \"部位限定原文片段或null\", "
            "\"exceptions\": [\"例外表述原文片段，如 图中注明者除外\"], "
            "\"requirement_kind\": 要求类型枚举值, "
            "\"value_text\": \"关键数值或等级的原文片段或null\"}。",
            f"subject_kinds 枚举：{list(SUBJECT_KIND_ENUM)}；"
            "规则适用于全部构件（如'本工程所有构件'）时用 [\"all\"]。",
            f"requirement_kind 枚举：{list(REQUIREMENT_KIND_ENUM)}。",
            "防伪要求：subject_terms 中每个 term 必须是该规则 source_text 的逐字片段；"
            "语义映射允许（如'梁板'映射 beam+slab），但映射依据词必须可回查；",
            "value_text / exceptions / location_text / storey_scope 必须是 source_text 的逐字片段，"
            "没有对应内容时置 null 或空列表。",
            "evidence_refs 只能取自该规则的 evidence_refs，不得跨规则引用。",
            "只使用提供的规则文字，不得引入外部知识。",
        ],
        "items": [
            {
                "rule_id": rule["rule_id"],
                "drawing_number": rule.get("drawing_number"),
                "subject": rule.get("subject"),
                "scope_text": rule.get("scope_text"),
                "requirement": rule.get("requirement"),
                "value_text": rule.get("value_text"),
                "applicability": rule.get("applicability"),
                "source_text": rule.get("source_text"),
                "evidence_refs": rule.get("evidence_refs") or [],
            }
            for rule in batch
        ],
        "unknown_policy": "不确定的字段置null；不得编造原文中不存在的构件词或范围。",
    }
    return build_prompt_envelope("条款作用域绑定", prompt_input)


def _validated_expressions(
    data: Any,
    *,
    batch: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    by_id = {str(rule["rule_id"]): rule for rule in batch}
    expressions: dict[str, dict[str, Any]] = {}
    if not isinstance(data, Mapping):
        return expressions
    for proposal in data.get("proposals") or []:
        if not isinstance(proposal, Mapping):
            continue
        rule_id = str(proposal.get("field") or "")
        rule = by_id.get(rule_id)
        if rule is None:
            continue
        value = proposal.get("value")
        if not isinstance(value, Mapping):
            continue
        expressions[rule_id] = _validate_expression(value, rule)
    return expressions


def _validate_expression(
    value: Mapping[str, Any],
    rule: Mapping[str, Any],
) -> dict[str, Any]:
    source_text = normalise_text(str(rule.get("source_text") or ""))
    reasons: list[str] = []

    subject_kinds = [
        str(kind)
        for kind in (value.get("subject_kinds") or [])
        if enum_supported(kind, SUBJECT_KIND_ENUM)
    ]
    rejected_kinds = [
        str(kind)
        for kind in (value.get("subject_kinds") or [])
        if not enum_supported(kind, SUBJECT_KIND_ENUM)
    ]
    if rejected_kinds:
        reasons.append(f"subject_kinds_not_in_enum:{rejected_kinds}")
    # subject_kinds 为空是合法答案：条款不以构件类型为作用对象
    # （如施工图修改、标高基准、基坑开槽等），如实标 member_scoped=False。

    subject_terms: list[dict[str, Any]] = []
    for item in value.get("subject_terms") or []:
        if not isinstance(item, Mapping):
            continue
        term = normalise_text(str(item.get("term") or ""))
        kinds = [
            str(kind)
            for kind in (item.get("kinds") or [])
            if enum_supported(kind, SUBJECT_KIND_ENUM)
        ]
        supported = bool(term) and text_supported_by_texts(term, [source_text])
        subject_terms.append(
            {
                "term": term,
                "kinds": kinds,
                "term_found_in_source": supported,
            }
        )
        if not supported:
            reasons.append(f"subject_term_not_found_verbatim:{term}")

    # 每个非 all 的 subject_kind 必须有可回查依据词支撑。
    supported_kinds = {
        kind
        for item in subject_terms
        if item["term_found_in_source"]
        for kind in item["kinds"]
    }
    for kind in subject_kinds:
        if kind == "all":
            if not ALL_SCOPE_MARKER_RE.search(source_text):
                reasons.append("all_scope_without_marker_word_in_source")
        elif kind not in supported_kinds:
            reasons.append(f"subject_kind_without_supported_term:{kind}")

    def _verbatim_or_none(name: str) -> str | None:
        raw = value.get(name)
        if raw in (None, ""):
            return None
        text = normalise_text(str(raw))
        if not text_supported_by_texts(text, [source_text]):
            reasons.append(f"{name}_not_found_verbatim:{text}")
        return text

    storey_scope = _verbatim_or_none("storey_scope")
    location_text = _verbatim_or_none("location_text")
    value_text = _verbatim_or_none("value_text")

    exceptions: list[str] = []
    for raw in value.get("exceptions") or []:
        text = normalise_text(str(raw))
        if not text:
            continue
        if not text_supported_by_texts(text, [source_text]):
            reasons.append(f"exception_not_found_verbatim:{text}")
        exceptions.append(text)

    requirement_kind = str(value.get("requirement_kind") or "")
    if not enum_supported(requirement_kind, REQUIREMENT_KIND_ENUM):
        reasons.append(f"requirement_kind_not_in_enum:{requirement_kind}")

    return {
        "state": "validated" if not reasons else "unresolved",
        "validation_reasons": reasons,
        "member_scoped": bool(subject_kinds),
        "subject_kinds": sorted(set(subject_kinds)),
        "subject_terms": subject_terms,
        "storey_scope": storey_scope,
        "location_text": location_text,
        "exceptions": exceptions,
        "requirement_kind": requirement_kind or None,
        "value_text": value_text,
    }


def _merge_rule_samples(
    samples: Sequence[Mapping[str, Any]],
    *,
    total_attempts: int,
) -> dict[str, Any]:
    """单条规则的两次采样一致性合并（注入 merge_attempt_maps 的回调）。

    绑定对象由 subject_kinds 决定，因此一致性以 subject_kinds 为准；
    requirement_kind 是分类标签，词界分歧（如 rebar vs detailing）不影响
    绑定对象，如实记录 requirement_kind_agreement=False 并保留两个候选。
    """

    validated = [item for item in samples if item["state"] == "validated"]
    if not samples:
        return {
            "state": "no_llm_expression",
            "sampling": f"0/{total_attempts}",
        }
    if not validated:
        outcome = dict(samples[0])
        outcome["state"] = "unvalidated_expression"
        outcome["sampling"] = f"0/{len(samples)} validated"
        outcome["sample_expressions"] = [dict(item) for item in samples]
        return outcome
    scope_keys = {
        (
            tuple(item["subject_kinds"]),
            str(item.get("storey_scope") or ""),
            str(item.get("location_text") or ""),
        )
        for item in validated
    }
    value_keys = {str(item.get("value_text") or "") for item in validated}
    if len(scope_keys) != 1 or len(value_keys) > 1:
        return {
            "state": "samples_disagree",
            "sampling": (
                f"{len(validated)}/{len(samples)} validated, "
                + (
                    "subject_kinds_disagree"
                    if len(scope_keys) != 1
                    else "value_text_disagree"
                )
            ),
            "disagreeing_expressions": list(validated),
        }
    outcome = dict(validated[0])
    outcome["state"] = (
        "consistent" if len(validated) > 1 else "single_sample_validated"
    )
    outcome["sampling"] = (
        f"{len(validated)}/{len(samples)} validated, consistent"
        if len(validated) > 1
        else f"1/{len(samples)} validated, single_sample"
    )
    requirement_kinds = sorted(
        {
            str(item["requirement_kind"] or "")
            for item in validated
            if item.get("requirement_kind")
        }
    )
    outcome["requirement_kind_agreement"] = len(requirement_kinds) <= 1
    if len(requirement_kinds) > 1:
        outcome["requirement_kind_alternatives"] = requirement_kinds
    # 合并两次采样的例外表述，防漏。
    for item in validated[1:]:
        for text in item["exceptions"]:
            if text not in outcome["exceptions"]:
                outcome["exceptions"].append(text)
    return outcome


def _bind_rule(
    rule: Mapping[str, Any],
    expression: Mapping[str, Any] | None,
    objects: Sequence[Mapping[str, Any]],
    specific_assertions: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "rule_id": rule["rule_id"],
        "drawing_number": rule.get("drawing_number"),
        "subject": rule.get("subject"),
        "requirement": rule.get("requirement"),
        "value_text": rule.get("value_text"),
        "source_text": rule.get("source_text"),
        "evidence_refs": list(rule.get("evidence_refs") or []),
        "scope_expression": dict(expression) if expression else None,
    }
    state = (expression or {}).get("state")
    if state != "consistent":
        record["binding_status"] = {
            "no_llm_expression": "not_bound_no_expression",
            "unvalidated_expression": "not_bound_expression_unvalidated",
            "samples_disagree": "not_bound_samples_disagree",
            "single_sample_validated": "not_bound_single_sample",
            None: "not_bound_no_expression",
        }.get(state, "not_bound_no_expression")
        record["bindings"] = []
        return record

    if not (expression or {}).get("member_scoped", True):
        record["binding_status"] = "not_member_scoped"
        record["bindings"] = []
        record["matching_note"] = (
            "条款不以构件类型为作用对象（如施工组织/图纸管理/场地类要求），"
            "不参与构件绑定，如实登记。"
        )
        return record

    matched = _match_objects(expression or {}, objects)
    if not matched:
        record["binding_status"] = "no_matching_objects"
        record["bindings"] = []
        record["matching_note"] = (
            "作用域表达式在当前对象全集（element_class 已判定的构件组）中无匹配对象；"
            "对象全集尚不含梁/板/墙等类型时属如实无匹配，非错误。"
        )
        return record

    rule_grade = _concrete_grade(expression or {}, rule)
    bindings: list[dict[str, Any]] = []
    for obj in matched:
        binding: dict[str, Any] = {
            "object_id": obj["object_id"],
            "element_class": obj["element_class"],
            "matched_via": obj["matched_via"],
        }
        override = _specific_override(
            rule_grade,
            specific_assertions.get(obj["object_id"], ()),
        )
        if override:
            binding["binding_status"] = "overridden_by_specific"
            binding["overridden_by"] = override["assertion_ids"]
            binding["conflict"] = override["conflict"]
        else:
            binding["binding_status"] = "rule_applies"
            if rule_grade and specific_assertions.get(obj["object_id"]):
                binding["comparison"] = {
                    "rule_value": rule_grade,
                    "specific_values": sorted(
                        {
                            item["strength_grade"]
                            for item in specific_assertions[obj["object_id"]]
                        }
                    ),
                    "note": "规则值与具体标注一致或不可比，无压倒关系。",
                }
        bindings.append(binding)
    record["binding_status"] = "bound"
    record["bindings"] = bindings
    return record


def _match_objects(
    expression: Mapping[str, Any],
    objects: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    subject_kinds = list(expression.get("subject_kinds") or [])
    allowed_classes: set[str] | None = set()
    kind_by_class: dict[str, str] = {}
    if "all" in subject_kinds:
        for item in expression.get("subject_terms") or []:
            if not item.get("term_found_in_source"):
                continue
            for kind in item.get("kinds") or []:
                for element_class in SUBJECT_KIND_TO_ELEMENT_CLASSES.get(kind, ()):
                    allowed_classes.add(element_class)
                    kind_by_class.setdefault(element_class, kind)
        for kind in subject_kinds:
            if kind == "all":
                continue
            for element_class in SUBJECT_KIND_TO_ELEMENT_CLASSES.get(kind, ()):
                allowed_classes.add(element_class)
                kind_by_class.setdefault(element_class, kind)
        if not allowed_classes:
            allowed_classes = set()
    else:
        for kind in subject_kinds:
            for element_class in SUBJECT_KIND_TO_ELEMENT_CLASSES.get(kind, ()):
                allowed_classes.add(element_class)
                kind_by_class.setdefault(element_class, kind)
    matched: dict[str, dict[str, Any]] = {}
    for obj in objects:
        element_class = str(obj["element_class"])
        if allowed_classes is not None and element_class not in allowed_classes:
            continue
        if not _object_matches_storey(obj, expression.get("storey_scope")):
            continue
        if not _object_matches_location(obj, expression.get("location_text")):
            continue
        if _object_excluded(obj, expression.get("exceptions") or ()):
            continue
        via = kind_by_class.get(element_class, "all")
        matched.setdefault(obj["object_id"], {**obj, "matched_via": via})
    return sorted(matched.values(), key=lambda item: item["object_id"])


def _level_texts(level: Any) -> list[str]:
    if isinstance(level, str):
        return [level]
    if not isinstance(level, Mapping):
        return []
    texts: list[str] = []
    for key in (
        "scope_raw",
        "source_expression",
        "bottom_level_ref",
        "top_level_ref",
        "name",
    ):
        value = level.get(key)
        if value not in (None, ""):
            texts.append(str(value))
    return texts


def _object_matches_storey(obj: Mapping[str, Any], storey_scope: Any) -> bool:
    if storey_scope in (None, ""):
        return True
    texts = _level_texts(obj.get("level_scope"))
    if not texts:
        return False
    needle = compact_text(str(storey_scope))
    return any(
        needle in compact_text(text) or compact_text(text) in needle for text in texts
    )


def _object_matches_location(obj: Mapping[str, Any], location_text: Any) -> bool:
    if location_text in (None, ""):
        return True
    texts: list[str] = []
    grid = obj.get("grid_location")
    if isinstance(grid, Mapping):
        texts.extend(str(value) for value in grid.values() if value not in (None, ""))
    elif grid not in (None, ""):
        texts.append(str(grid))
    mark = obj.get("member_mark")
    if isinstance(mark, Mapping):
        texts.append(str(mark.get("value") or mark))
    elif mark not in (None, ""):
        texts.append(str(mark))
    if not texts:
        return False
    needle = compact_text(str(location_text))
    return any(needle in compact_text(text) for text in texts)


def _object_excluded(obj: Mapping[str, Any], exceptions: Iterable[Any]) -> bool:
    mark = obj.get("member_mark")
    if isinstance(mark, Mapping):
        mark_text = str(mark.get("value") or "")
    else:
        mark_text = str(mark or "")
    if not mark_text:
        return False
    compact_mark = compact_text(mark_text)
    for exception in exceptions:
        text = compact_text(str(exception or ""))
        if text and (text in compact_mark or compact_mark in text):
            return True
    return False


def _concrete_grade(
    expression: Mapping[str, Any],
    rule: Mapping[str, Any],
) -> str | None:
    """材料等级规则的可比值（当前只对混凝土强度等级做效力层级比较）。"""

    if expression.get("requirement_kind") != "material_grade":
        return None
    # 两次采样对 requirement_kind 有分歧时不做效力层级比较，避免误裁决。
    if expression.get("requirement_kind_agreement") is False:
        return None
    for text in (expression.get("value_text"), rule.get("value_text")):
        if not text:
            continue
        match = CONCRETE_GRADE_RE.search(str(text))
        if match:
            return match.group(0)
    return None


def _specific_override(
    rule_grade: str | None,
    specific: Iterable[Mapping[str, Any]],
) -> dict[str, Any] | None:
    if rule_grade is None:
        return None
    conflicting = [
        item
        for item in specific
        if item["strength_grade"] and item["strength_grade"] != rule_grade
    ]
    if not conflicting:
        return None
    return {
        "assertion_ids": sorted({item["assertion_id"] for item in conflicting}),
        "conflict": {
            "rule_value": rule_grade,
            "specific_values": sorted(
                {item["strength_grade"] for item in conflicting}
            ),
            "resolution": "specific_overrides_general",
        },
    }


def _binding_stats(bound_rules: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    bindings = [
        binding
        for rule in bound_rules
        for binding in rule.get("bindings") or []
    ]
    return {
        "rules_total": len(bound_rules),
        "rules_bound": sum(
            1 for rule in bound_rules if rule["binding_status"] == "bound"
        ),
        "rules_not_member_scoped": sum(
            1
            for rule in bound_rules
            if rule["binding_status"] == "not_member_scoped"
        ),
        "rules_no_matching_objects": sum(
            1
            for rule in bound_rules
            if rule["binding_status"] == "no_matching_objects"
        ),
        "rules_not_bound_samples_disagree": sum(
            1
            for rule in bound_rules
            if rule["binding_status"] == "not_bound_samples_disagree"
        ),
        "rules_not_bound_other": sum(
            1
            for rule in bound_rules
            if rule["binding_status"]
            in ("not_bound_no_expression", "not_bound_expression_unvalidated")
        ),
        "bindings_total": len(bindings),
        "bindings_rule_applies": sum(
            1 for item in bindings if item["binding_status"] == "rule_applies"
        ),
        "bindings_overridden_by_specific": sum(
            1
            for item in bindings
            if item["binding_status"] == "overridden_by_specific"
        ),
    }


def _class_counts(objects: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for obj in objects:
        counts[obj["element_class"]] = counts.get(obj["element_class"], 0) + 1
    return counts


def scope_rule_predicate(rule_id: str, requirement_kind: str | None) -> str:
    """规则绑定断言的谓词：按规则唯一，避免异质规则互踩产生伪冲突。"""

    return f"scope_rule:{requirement_kind or 'other'}:{digest(rule_id)[:8]}"
