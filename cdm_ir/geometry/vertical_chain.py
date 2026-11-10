"""桩/承台竖向链求解器：把知识层证据确定性地落到基础构件竖向参数。

输入（全部按现有落盘文件格式只读）：
- building-model 目录：``building_objects.jsonl`` 中的 PileInstance / PileCapInstance。
- knowledge 目录：``structured_tables.json`` 中 state=="validated" 的
  pile_schedule / pile_cap_schedule 行（数值单位为米，字段名以 ``_m`` 收尾）。
- assertion-resolution 目录（可选）：``property_selections.jsonl`` 中
  adopted_* 的属性裁决，用于 mark 交叉核对与承台竖向属性的通用兜底。

数值纪律：
- 每个输出数值要么逐字来自证据行（带 evidence_refs 回链），要么由
  ``vertical_basis`` 里声明的确定性算式推出（如 ``head_minus_length``）。
- 桩型号/标记与表行的匹配只走逐字（strip 后全等）规则；匹配不上、
  匹配歧义、证据缺失一律如实标 unresolved，绝不默认。

注：读取 JSONL 的逻辑与 ``cdm_ir/geometry/builder.py`` 的 ``_read_jsonl``
一致；为遵守"不改现有文件"的约束在本模块内复制实现（来源已注明）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from cdm_ir.bindings.pile_cap_regions import harvest_detail_cap_verticals
from cdm_ir.bindings.propagation import propagate_type_invariants

SCHEMA_VERSION = "0.1.0"

_ADOPTED_PREFIX = "adopted"

# 承台竖向属性在裁决层可能使用的谓词别名（通用兜底；当前数据里没有）。
_CAP_TOP_PREDICATES = ("top_elevation_m", "top_elevation", "elevation")
_CAP_THICKNESS_PREDICATES = ("thickness_m", "vertical_thickness", "thickness")
# 桩竖向属性在裁决层可能使用的谓词别名（通用兜底；当前数据里没有）。
_PILE_HEAD_PREDICATES = ("head_elevation_m", "head_elevation")


def solve_vertical_chains(
    building_model_dir: str | Path,
    knowledge_dir: str | Path,
    assertion_resolution_dir: str | Path | None = None,
    documents_dir: str | Path | None = None,
) -> dict[str, Any]:
    """求解全部基础构件实例的竖向参数，返回可直接落盘的字典。

    返回值 ``results`` 是 ``object_id -> record`` 的映射；桩记录含
    ``head_elevation_m / toe_elevation_m / length_m``，承台记录含
    ``top_elevation_m / bottom_elevation_m / thickness_m``，均带
    ``vertical_basis / evidence_refs / assertion_refs / status``。
    """

    model_root = Path(building_model_dir).expanduser().resolve()
    knowledge_root = Path(knowledge_dir).expanduser().resolve()
    instances = [
        item
        for item in _read_jsonl(model_root / "building_objects.jsonl")
        if item.get("object_type") in {"PileInstance", "PileCapInstance"}
    ]
    pile_rows, cap_rows = _load_schedule_rows(knowledge_root / "structured_tables.json")
    selections = (
        _load_property_selections(
            Path(assertion_resolution_dir).expanduser().resolve()
            / "property_selections.jsonl"
        )
        if assertion_resolution_dir is not None
        else {}
    )
    documents_root = (
        Path(documents_dir).expanduser().resolve()
        if documents_dir is not None
        else model_root.parent / "documents"
    )
    cap_notes = (
        harvest_pile_cap_verticals(documents_root)
        if documents_root.is_dir()
        else {}
    )

    results: dict[str, dict[str, Any]] = {}
    for instance in instances:
        if instance.get("object_type") == "PileInstance":
            record = _solve_pile(instance, pile_rows, selections)
        else:
            record = _solve_pile_cap(instance, cap_rows, selections, cap_notes)
        results[record["object_id"]] = record

    status_counts: dict[str, int] = {}
    class_counts: dict[str, int] = {}
    for record in results.values():
        status_counts[record["status"]] = status_counts.get(record["status"], 0) + 1
        key = record["element_class"] + ":" + record["status"]
        class_counts[key] = class_counts.get(key, 0) + 1
    summary = {
        "instances": len(results),
        "piles": sum(1 for r in results.values() if r["element_class"] == "pile"),
        "pile_caps": sum(
            1 for r in results.values() if r["element_class"] == "pile_cap"
        ),
        "statuses": dict(sorted(status_counts.items())),
        "statuses_by_element_class": dict(sorted(class_counts.items())),
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "object_type": "FoundationVerticalChainSolution",
        "inputs": {
            "building_model_dir": str(model_root),
            "knowledge_dir": str(knowledge_root),
            "assertion_resolution_dir": (
                str(Path(assertion_resolution_dir).expanduser().resolve())
                if assertion_resolution_dir is not None
                else None
            ),
            "documents_dir": str(documents_root) if documents_root.is_dir() else None,
        },
        "results": results,
        "summary": summary,
    }


# ---------------------------------------------------------------------------
# 桩
# ---------------------------------------------------------------------------


def _solve_pile(
    instance: Mapping[str, Any],
    schedule_rows: list[dict[str, Any]],
    selections: Mapping[tuple[str, str], dict[str, Any]],
) -> dict[str, Any]:
    object_id = str(instance.get("pile_instance_id") or instance.get("object_id"))
    base = {
        "object_id": object_id,
        "object_type": "PileInstance",
        "element_class": "pile",
        "mark": None,
        "head_elevation_m": None,
        "toe_elevation_m": None,
        "length_m": None,
        "vertical_basis": "",
        "evidence_refs": [],
        "assertion_refs": [],
        "match": None,
        "missing_parameters": ["head_elevation_m", "toe_elevation_m", "length_m"],
        "status": "",
    }

    mark, mark_refs, mark_error = _adopted_mark(instance, "pile_mark", selections)
    base["mark"] = mark
    base["assertion_refs"] = mark_refs["assertion_refs"]
    if mark_error is not None:
        base["status"] = mark_error
        base["vertical_basis"] = "unresolved_" + mark_error
        _apply_unmarked_pile_invariants(base, schedule_rows)
        return base

    matched = [row for row in schedule_rows if row["mark"] == mark]
    if not matched:
        base["status"] = "unresolved_mark_not_in_schedule"
        base["vertical_basis"] = (
            f"unresolved_no_pile_schedule_row_matches_mark:{mark}"
        )
        return base
    if len(matched) > 1:
        base["status"] = "unresolved_ambiguous_schedule_rows"
        base["vertical_basis"] = (
            f"unresolved_multiple_pile_schedule_rows_match_mark:{mark}"
        )
        base["match"] = {
            "rule": "exact_mark_string_match",
            "candidates": [row["row_field"] for row in matched],
        }
        return base

    row = matched[0]
    head = _as_meters(row["values"].get("top_elevation_relative_m"))
    length = _as_meters(row["values"].get("pile_length_m"))
    toe = _as_meters(row["values"].get("toe_elevation_m"))
    if head is None:
        selection = _adopted_selection(
            instance, _PILE_HEAD_PREDICATES, selections
        )
        if selection is not None:
            head = _as_meters(selection["selected_value"])
            base["assertion_refs"] = _merge(
                base["assertion_refs"], selection["assertion_refs"]
            )

    base["match"] = {
        "rule": "exact_mark_string_match",
        "table_id": row["table_id"],
        "row_field": row["row_field"],
        "source_text": row.get("source_text"),
    }
    base["evidence_refs"] = _merge(row["evidence_refs"], mark_refs["evidence_refs"])

    missing = []
    if head is None:
        missing.append("head_elevation_m")
    if length is None and toe is None:
        missing.append("toe_elevation_or_length")
    if missing:
        base["missing_parameters"] = missing
        base["status"] = "unresolved_schedule_row_incomplete"
        base["vertical_basis"] = (
            "unresolved_matched_schedule_row_missing_fields:" + ",".join(missing)
        )
        base["head_elevation_m"] = head
        base["length_m"] = length
        base["toe_elevation_m"] = toe
        return base

    basis_parts = [
        f"pile_schedule_row_mark_match:{mark}",
        f"head=schedule.top_elevation_relative_m:{_fmt(head)}",
    ]
    if toe is None:
        toe = round(head - length, 9)
        basis_parts.append(f"length=schedule.pile_length_m:{_fmt(length)}")
        basis_parts.append(
            f"toe=head_minus_length: {_fmt(head)} - {_fmt(length)} = {_fmt(toe)}"
        )
    elif length is None:
        length = round(head - toe, 9)
        basis_parts.append(f"toe=schedule.toe_elevation_m:{_fmt(toe)}")
        basis_parts.append(
            f"length=head_minus_toe: {_fmt(head)} - {_fmt(toe)} = {_fmt(length)}"
        )
    else:
        basis_parts.append(f"length=schedule.pile_length_m:{_fmt(length)}")
        basis_parts.append(f"toe=schedule.toe_elevation_m:{_fmt(toe)}")

    base["head_elevation_m"] = head
    base["toe_elevation_m"] = toe
    base["length_m"] = length
    base["missing_parameters"] = []
    base["vertical_basis"] = "; ".join(basis_parts)
    base["status"] = "resolved"
    return base


def _apply_unmarked_pile_invariants(
    base: dict[str, Any],
    schedule_rows: Sequence[Mapping[str, Any]],
) -> None:
    """Keep shared catalog fields; never adopt ZH1/ZH2 or a unique head."""

    candidates = [
        {
            "type_ref": f"pile-type:{row['mark']}",
            "pile_mark": row["mark"],
            "profile": (row.get("values") or {}).get("pile_type_text"),
            "pile_length_m": _as_meters((row.get("values") or {}).get("pile_length_m")),
            "head_elevation_m": _as_meters(
                (row.get("values") or {}).get("top_elevation_relative_m")
            ),
            "toe_elevation_m": _as_meters(
                (row.get("values") or {}).get("toe_elevation_m")
            ),
            "material": (row.get("values") or {}).get("concrete_grade"),
            "evidence_refs": list(row.get("evidence_refs") or []),
        }
        for row in schedule_rows
        if row.get("mark")
    ]
    if not candidates:
        return
    record = propagate_type_invariants(
        instance_id=str(base["object_id"]),
        type_candidates=candidates,
        adopted_mark=None,
    )
    length = (record.get("slots") or {}).get("vertical.length") or {}
    if str(length.get("status") or "") != "resolved_invariant":
        return
    value = _as_meters(length.get("value"))
    if value is None:
        return
    base["length_m"] = value
    base["mark"] = None
    base["head_elevation_m"] = None
    base["toe_elevation_m"] = None
    base["evidence_refs"] = _merge(base.get("evidence_refs") or [], length.get("evidence_refs") or [])
    base["missing_parameters"] = ["head_elevation_m", "toe_elevation_m"]
    base["vertical_basis"] = (
        f"{base.get('vertical_basis') or 'unresolved_no_adopted_mark'}; "
        f"length=type_candidate_invariant:{_fmt(value)}"
    )
    base["match"] = {
        "rule": "type_candidate_invariant",
        "type_candidates": list(record.get("type_candidates") or []),
        "propagated": ["length_m"],
        "forbidden": ["pile_mark", "head_elevation_m", "toe_elevation_m"],
    }


# ---------------------------------------------------------------------------
# 承台
# ---------------------------------------------------------------------------


def _solve_pile_cap(
    instance: Mapping[str, Any],
    schedule_rows: list[dict[str, Any]],
    selections: Mapping[tuple[str, str], dict[str, Any]],
    harvest: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    object_id = str(instance.get("pile_cap_instance_id") or instance.get("object_id"))
    base = {
        "object_id": object_id,
        "object_type": "PileCapInstance",
        "element_class": "pile_cap",
        "mark": None,
        "top_elevation_m": None,
        "bottom_elevation_m": None,
        "thickness_m": None,
        "vertical_basis": "",
        "evidence_refs": [],
        "assertion_refs": [],
        "match": None,
        "missing_parameters": ["top_elevation_m", "thickness_m"],
        "status": "",
    }

    mark, mark_refs, mark_error = _adopted_mark(instance, "pile_cap_mark", selections)
    base["mark"] = mark
    base["assertion_refs"] = mark_refs["assertion_refs"]
    if mark_error is not None:
        base["status"] = mark_error
        base["vertical_basis"] = "unresolved_" + mark_error
        return base

    top = thickness = None
    evidence: list[str] = []
    basis_parts: list[str] = []

    matched = [row for row in schedule_rows if row["mark"] == mark]
    if len(matched) > 1:
        base["status"] = "unresolved_ambiguous_schedule_rows"
        base["vertical_basis"] = (
            f"unresolved_multiple_pile_cap_schedule_rows_match_mark:{mark}"
        )
        base["match"] = {
            "rule": "exact_mark_string_match",
            "candidates": [row["row_field"] for row in matched],
        }
        return base
    if len(matched) == 1:
        row = matched[0]
        top = _as_meters(row["values"].get("top_elevation_m"))
        thickness = _as_meters(row["values"].get("thickness_m"))
        evidence = _merge(evidence, row["evidence_refs"])
        base["match"] = {
            "rule": "exact_mark_string_match",
            "table_id": row["table_id"],
            "row_field": row["row_field"],
            "source_text": row.get("source_text"),
        }
        if top is not None:
            basis_parts.append(
                f"top=pile_cap_schedule.top_elevation_m:{_fmt(top)}"
            )
        if thickness is not None:
            basis_parts.append(
                f"thickness=pile_cap_schedule.thickness_m:{_fmt(thickness)}"
            )

    if top is None:
        selection = _adopted_selection(instance, _CAP_TOP_PREDICATES, selections)
        if selection is not None:
            top = _as_meters(selection["selected_value"])
            if top is not None:
                base["assertion_refs"] = _merge(
                    base["assertion_refs"], selection["assertion_refs"]
                )
                basis_parts.append(
                    f"top=adopted_property_selection.{selection['predicate']}:{_fmt(top)}"
                )
    if thickness is None:
        selection = _adopted_selection(
            instance, _CAP_THICKNESS_PREDICATES, selections
        )
        if selection is not None:
            thickness = _as_meters(selection["selected_value"])
            if thickness is not None:
                base["assertion_refs"] = _merge(
                    base["assertion_refs"], selection["assertion_refs"]
                )
                basis_parts.append(
                    "thickness=adopted_property_selection."
                    f"{selection['predicate']}:{_fmt(thickness)}"
                )

    note = None
    if harvest:
        if mark:
            note = harvest.get(str(mark).upper())
        elif len(harvest) == 1:
            note = next(iter(harvest.values()))
    if note is not None:
        if top is None and note.get("top_elevation_m") is not None:
            top = float(note["top_elevation_m"])
            basis_parts.append(
                f"top=pile_cap_plan_annotation.top_elevation_m:{_fmt(top)}"
            )
        if thickness is None and note.get("thickness_m") is not None:
            thickness = float(note["thickness_m"])
            basis_parts.append(
                f"thickness=pile_cap_plan_annotation.thickness_m:{_fmt(thickness)}"
            )
        evidence = _merge(evidence, note.get("evidence_refs") or [])

    base["top_elevation_m"] = top
    base["thickness_m"] = thickness
    base["evidence_refs"] = _merge(evidence, mark_refs["evidence_refs"])

    missing = []
    if top is None:
        missing.append("top_elevation_m")
    if thickness is None:
        missing.append("thickness_m")
    if missing:
        base["missing_parameters"] = missing
        base["status"] = "unresolved_missing_evidence"
        base["vertical_basis"] = (
            "unresolved_no_adopted_vertical_evidence_for_pile_cap:"
            + ",".join(missing)
        )
        return base

    bottom = round(top - thickness, 9)
    basis_parts.append(
        f"bottom=top_minus_thickness: {_fmt(top)} - {_fmt(thickness)} = {_fmt(bottom)}"
    )
    base["bottom_elevation_m"] = bottom
    base["missing_parameters"] = []
    base["vertical_basis"] = "; ".join(basis_parts)
    base["status"] = "resolved"
    return base


def harvest_pile_cap_verticals(
    documents_dir: str | Path,
) -> dict[str, dict[str, Any]]:
    """从承台平面/详图标注收割 mark → 顶标高/厚度，不猜图例。

    决策在 ``cdm_ir.bindings.pile_cap_regions``：按 DetailRegion / 对齐簇绑定；
    仅当一簇恰好一个编号、两个标高时回退到旧的单编号启发式。
    """

    return harvest_detail_cap_verticals(documents_dir)


# ---------------------------------------------------------------------------
# mark 与裁决
# ---------------------------------------------------------------------------


def _adopted_mark(
    instance: Mapping[str, Any],
    predicate: str,
    selections: Mapping[tuple[str, str], dict[str, Any]],
) -> tuple[str | None, dict[str, list[str]], str | None]:
    """取实例已裁决的 mark；返回 (mark, 回链引用, 错误状态或 None)。

    优先级：assertion-resolution 的 adopted 选择 > 实例 property_states
    里 adopted_* 状态的属性。两处都有且不一致 → mark 冲突；两处都没有
    adopted 记录 → 视为无已裁决 mark，不做任何默认。
    """

    refs: dict[str, list[str]] = {"assertion_refs": [], "evidence_refs": []}
    state = (instance.get("property_states") or {}).get(predicate) or {}
    state_adopted = str(state.get("status") or "").startswith(_ADOPTED_PREFIX)
    state_mark = _string_value(instance.get(predicate)) if state_adopted else None
    if state_adopted:
        refs["assertion_refs"] = _merge(
            refs["assertion_refs"], state.get("assertion_refs") or []
        )
        refs["evidence_refs"] = _merge(
            refs["evidence_refs"], state.get("evidence_refs") or []
        )

    selection = None
    group_ref = instance.get("candidate_group_ref")
    if group_ref is not None:
        selection = selections.get((str(group_ref), predicate))
    selection_mark = (
        _string_value(selection["selected_value"]) if selection is not None else None
    )
    if selection is not None:
        refs["assertion_refs"] = _merge(
            refs["assertion_refs"], selection["assertion_refs"]
        )

    if selection_mark is not None and state_mark is not None:
        if selection_mark != state_mark:
            return None, refs, "mark_conflict_between_resolution_and_instance"
        return selection_mark, refs, None
    if selection_mark is not None:
        return selection_mark, refs, None
    if state_mark is not None:
        return state_mark, refs, None
    return None, refs, "no_adopted_mark"


def _adopted_selection(
    instance: Mapping[str, Any],
    predicates: Iterable[str],
    selections: Mapping[tuple[str, str], dict[str, Any]],
) -> dict[str, Any] | None:
    group_ref = instance.get("candidate_group_ref")
    if group_ref is None:
        return None
    for predicate in predicates:
        selection = selections.get((str(group_ref), predicate))
        if selection is not None:
            return selection
    return None


def _load_property_selections(path: Path) -> dict[tuple[str, str], dict[str, Any]]:
    selections: dict[tuple[str, str], dict[str, Any]] = {}
    for record in _read_jsonl(path):
        if not str(record.get("selection_status") or "").startswith(_ADOPTED_PREFIX):
            continue
        if not record.get("has_selected_value"):
            continue
        subject = record.get("subject_ref")
        predicate = record.get("predicate")
        if subject is None or predicate is None:
            continue
        assertion_refs = [
            str(ref)
            for ref in (
                record.get("selected_assertion_ref"),
                *(record.get("candidate_assertion_refs") or ()),
            )
            if ref
        ]
        selections[(str(subject), str(predicate))] = {
            "predicate": str(predicate),
            "selected_value": record.get("selected_value"),
            "assertion_refs": _merge([], assertion_refs),
        }
    return selections


# ---------------------------------------------------------------------------
# 结构化表读取
# ---------------------------------------------------------------------------


def _load_schedule_rows(
    path: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """从 structured_tables.json 读出已验证的桩表行与承台表行。"""

    pile_rows: list[dict[str, Any]] = []
    cap_rows: list[dict[str, Any]] = []
    if not path.is_file():
        return pile_rows, cap_rows
    payload = json.loads(path.read_text(encoding="utf-8"))
    for table in payload.get("tables") or []:
        if not isinstance(table, Mapping):
            continue
        table_id = str(table.get("table_id") or "")
        sections = table.get("sections") or {}
        if not isinstance(sections, Mapping):
            continue
        for kind, destination, mark_field in (
            ("pile_schedule", pile_rows, "pile_mark"),
            ("pile_cap_schedule", cap_rows, "pile_cap_mark"),
        ):
            section = sections.get(kind)
            if not isinstance(section, Mapping):
                continue
            for row in section.get("rows") or []:
                if not isinstance(row, Mapping):
                    continue
                if str(row.get("state") or "") != "validated":
                    continue
                values = row.get("values") or {}
                mark = _string_value(values.get(mark_field))
                if mark is None:
                    continue
                destination.append(
                    {
                        "table_id": table_id,
                        "row_field": str(row.get("field") or ""),
                        "mark": mark,
                        "values": dict(values),
                        "evidence_refs": _merge(
                            [str(table_id)] if table_id else [],
                            row.get("evidence_refs") or [],
                        ),
                        "source_text": row.get("source_text"),
                    }
                )
    return pile_rows, cap_rows


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


from cdm_ir.core.io import iter_jsonl as _read_jsonl  # noqa: E402（IO 收敛到 core）


def _string_value(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_meters(value: Any) -> float | None:
    """把逐字证据值读成米；单位不明确不做任何猜测。"""

    if isinstance(value, Mapping):
        unit = _string_value(value.get("unit"))
        inner = value.get("value")
        if unit not in (None, "m"):
            return None
        return _as_meters(inner)
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _fmt(value: float) -> str:
    text = f"{value:.9f}".rstrip("0").rstrip(".")
    return text if text else "0"


def _merge(existing: Iterable[str], extra: Iterable[Any]) -> list[str]:
    merged: list[str] = []
    for item in (*existing, *extra):
        text = str(item)
        if text and text not in merged:
            merged.append(text)
    return merged


# ---------------------------------------------------------------------------
# 命令行：产出验证报告
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 4:
        print(
            "usage: python -m cdm_ir.geometry.vertical_chain "
            "<building_model_dir> <knowledge_dir> <assertion_resolution_dir> "
            "<output_report_json>",
            file=sys.stderr,
        )
        return 2
    solution = solve_vertical_chains(args[0], args[1], args[2])
    destination = Path(args[3]).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(solution, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(solution["summary"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
