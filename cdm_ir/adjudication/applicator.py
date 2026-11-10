"""写回纯函数。开关默认关；管线路径不得翻开。"""

from __future__ import annotations

from typing import Any, Mapping

from .fingerprint import case_fingerprint

# 指挥官：任何路径不得把写回打开。测试可对合成 dict 显式传入 apply=True。
APPLY_ENABLED = False

KZ_MARKS = frozenset({"KZ1", "KZ2", "KZ3", "KZ4"})
FORBIDDEN_BASIS = frozenset({"nearest_text", "nearest_object"})


def assign_mark(option_id: str) -> str | None:
    if not option_id.startswith("assign:"):
        return None
    mark = option_id.split(":", 1)[1]
    return mark if mark in KZ_MARKS else None


def conflicts_code_rule(
    case: Mapping[str, Any],
    verdict: Mapping[str, Any],
) -> str | None:
    option_id = str(verdict.get("option_id") or "")
    mark = assign_mark(option_id)
    if mark is None and option_id.startswith("assign:"):
        return "new_mark_not_in_kz1_kz4"
    note = str(verdict.get("note") or "")
    lowered = note.lower()
    if "nearest_text" in lowered or "nearest_object" in lowered:
        return "nearest_binding_forbidden"
    kind = str((case.get("subject") or {}).get("kind") or "")
    if kind in {"slab", "door", "window"} and mark:
        return "no_mark_without_object_end"
    if option_id == "publish_as_index_bubble":
        return "index_bubble_promote_requires_commander"
    return None


def apply_verdict(
    case: Mapping[str, Any],
    verdict: Mapping[str, Any],
    *,
    apply: bool = False,
) -> dict[str, Any]:
    """返回身份字段补丁。``apply=False`` 时不产生写回。"""

    fingerprint = str(verdict.get("case_fingerprint") or "")
    expected = case_fingerprint(case) if "case_fingerprint" in case else fingerprint
    if fingerprint and expected and fingerprint != expected:
        return {
            "applied": False,
            "reason": "fingerprint_mismatch",
            "patch": None,
        }
    conflict = conflicts_code_rule(case, verdict)
    if conflict:
        return {
            "applied": False,
            "reason": conflict,
            "patch": None,
            "code_rule_conflict": conflict,
        }
    if not apply:
        return {"applied": False, "reason": "apply_disabled", "patch": None}

    if str(verdict.get("verdict") or "") != "chosen":
        return {"applied": False, "reason": "not_chosen", "patch": None}

    option_id = str(verdict.get("option_id") or "")
    mark = assign_mark(option_id)
    if mark and str(case.get("case_type") or "") == "kz_assign":
        evidence = [
            str(ref)
            for ref in (verdict.get("evidence_refs") or [])
            if str(ref).startswith("source-record:")
        ]
        return {
            "applied": True,
            "reason": "kz_assign",
            "patch": {
                "member_mark_candidates": [
                    {
                        "value": mark,
                        "basis": "llm_adjudication_kz_assign",
                        "evidence": evidence,
                    }
                ],
                "label_assignment_status": "chosen",
            },
        }
    return {"applied": False, "reason": "no_identity_patch", "patch": None}


def apply_verdicts(
    cases: Mapping[str, Mapping[str, Any]],
    verdicts: list[Mapping[str, Any]],
    *,
    apply: bool = False,
) -> list[dict[str, Any]]:
    return [
        apply_verdict(cases[str(row["case_id"])], row, apply=apply)
        for row in verdicts
        if str(row.get("case_id") or "") in cases
    ]
