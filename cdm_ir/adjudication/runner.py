"""闭集裁决 runner：LLMTaskRunner + 独立 output schema。禁止静默换模型。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.core.io import write_jsonl
from cdm_ir.llm import LLMProvider, LLMProviderError
from cdm_ir.llm.task_runner import (
    LLMTaskRunner,
    SampleOutcome,
    build_prompt_envelope,
    closed_evidence_refs,
    enum_supported,
    make_batches,
)

from .applicator import APPLY_ENABLED, apply_verdict, assign_mark
from .cases import leading_enumeration

PROJECT_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_SCHEMA = PROJECT_ROOT / "schemas" / "llm-adjudication-output.schema.json"
SCHEMA_VERDICT = "cdm.adjudication/1.0.0"
KZ_BATCH_SIZE = 8
NOTES_BATCH_SIZE = 30
CROSS_PAGE_BATCH_SIZE = 8
FORBIDDEN_KEYS = frozenset(
    {
        "geometry",
        "center",
        "radius",
        "bbox",
        "paper_diameter_mm",
        "thickness_mm",
        "offset",
        "coordinates",
        "point",
        "points",
    }
)
PROVIDER_UNAVAILABLE_MARKERS = (
    "timed out",
    "cannot use this model",
    "client network socket disconnected",
    "provider_unavailable",
    "aborted",
)
COORD_LIST_RE = re.compile(r"^\s*-?\d+(\.\d+)?\s*$")


def _is_provider_unavailable(error: str | None) -> bool:
    text = str(error or "").lower()
    if not text:
        return False
    return any(marker in text for marker in PROVIDER_UNAVAILABLE_MARKERS)


def _walk_forbidden(payload: Any) -> str | None:
    if isinstance(payload, Mapping):
        for key, value in payload.items():
            if str(key) in FORBIDDEN_KEYS:
                return str(key)
            found = _walk_forbidden(value)
            if found:
                return found
    elif isinstance(payload, list):
        if len(payload) in {2, 3} and all(
            isinstance(item, (int, float)) and not isinstance(item, bool)
            for item in payload
        ):
            return "coordinate_array"
        for item in payload:
            found = _walk_forbidden(item)
            if found:
                return found
    return None


def _quoted_corpus(case: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for item in case.get("evidence") or []:
        if isinstance(item, Mapping) and item.get("quoted_text"):
            parts.append(str(item["quoted_text"]))
        facts = item.get("facts") if isinstance(item, Mapping) else None
        if isinstance(facts, Mapping):
            for value in facts.values():
                if value is not None:
                    parts.append(str(value))
    for option in case.get("options") or []:
        if isinstance(option, Mapping):
            parts.append(str(option.get("option_id") or ""))
            parts.append(str(option.get("label") or ""))
    parts.append(str(case.get("original_text") or ""))
    return "\n".join(parts)


def _prompt_for(cases: Sequence[Mapping[str, Any]], batch_index: int) -> str:
    payload = {
        "task": "closed_set_adjudication",
        "batch": batch_index,
        "instructions": [
            "只从每案 options[].option_id 中选一个，或 unknown。",
            "evidence_refs 必须是该案 allowed_evidence_refs 的子集。",
            "禁止输出几何、坐标、新数字、新构件号、新 KZ 号。",
            "notes_structure 若选 accept_structured，value_text 必须是约束值 token（C30、HRB400、4.600、25）或 null，且 ∈ allowed_value_texts；禁止选条款首部序号；无数字约束时 value_text=null。",
            "note 一句话，不给坐标，不给补造方案。",
        ],
        "cases": [
            {
                "case_id": case["case_id"],
                "case_type": case["case_type"],
                "knowledge_card": case.get("knowledge_card"),
                "subject": case.get("subject"),
                "evidence": case.get("evidence"),
                "options": case.get("options"),
                "allowed_evidence_refs": case.get("allowed_evidence_refs"),
                "allowed_value_texts": case.get("allowed_value_texts"),
                "code_status_quo": case.get("code_status_quo"),
                "output_contract": case.get("output_contract"),
            }
            for case in cases
        ],
    }
    return build_prompt_envelope("闭集裁决", payload)


def _empty_verdict(
    case: Mapping[str, Any],
    *,
    verdict: str,
    option_id: str,
    note: str,
    model: str | None,
    cache_hit: bool,
    evidence_refs: Sequence[str] | None = None,
    conflict: str | None = None,
) -> dict[str, Any]:
    return {
        "schema_id": SCHEMA_VERDICT,
        "schema_version": "1.0.0",
        "case_id": case["case_id"],
        "case_fingerprint": case["case_fingerprint"],
        "case_type": case["case_type"],
        "option_id": option_id,
        "verdict": verdict,
        "evidence_refs": list(evidence_refs or []),
        "knowledge_entry_ids": list(
            (case.get("knowledge_card") or {}).get("entry_ids") or []
        ),
        "note": note,
        "code_rule_conflict": conflict,
        "applied": False,
        "model": model,
        "cache_hit": cache_hit,
    }


def _validate_model_row(
    case: Mapping[str, Any],
    raw: Mapping[str, Any],
    *,
    model: str | None,
    cache_hit: bool,
) -> dict[str, Any]:
    option_ids = {
        str(option.get("option_id"))
        for option in case.get("options") or []
        if isinstance(option, Mapping)
    }
    option_id = str(raw.get("option_id") or "")
    cited = closed_evidence_refs(
        raw.get("evidence_refs"),
        set(case.get("allowed_evidence_refs") or []),
    )
    raw_refs = [str(item) for item in (raw.get("evidence_refs") or [])]
    forbidden = _walk_forbidden(raw)
    note = str(raw.get("note") or "")
    value_text = raw.get("value_text")
    corpus = _quoted_corpus(case)

    if forbidden:
        return _empty_verdict(
            case,
            verdict="rejected_conflicts_code_rule",
            option_id="unknown" if "unknown" in option_ids else next(iter(option_ids)),
            note=f"输出含禁止字段 {forbidden}",
            model=model,
            cache_hit=cache_hit,
            conflict=forbidden,
        )
    if not enum_supported(option_id, option_ids):
        return _empty_verdict(
            case,
            verdict="refused",
            option_id="unknown" if "unknown" in option_ids else next(iter(option_ids)),
            note="option_id 不在闭集",
            model=model,
            cache_hit=cache_hit,
        )
    if raw_refs and len(cited) != len(raw_refs):
        return _empty_verdict(
            case,
            verdict="refused",
            option_id="unknown" if "unknown" in option_ids else next(iter(option_ids)),
            note="evidence_refs 超出 allowed",
            model=model,
            cache_hit=cache_hit,
        )
    mark = assign_mark(option_id)
    if mark and mark not in corpus:
        return _empty_verdict(
            case,
            verdict="rejected_conflicts_code_rule",
            option_id="unknown",
            note="新 mark 未出现在证据或选项",
            model=model,
            cache_hit=cache_hit,
            conflict="new_mark",
        )
    if option_id == "accept_structured" and value_text not in (None, ""):
        text = str(value_text)
        allowed_values = list(case.get("allowed_value_texts") or [])
        original = str(case.get("original_text") or corpus)
        if (
            text not in original
            or text not in allowed_values
            or text == (leading_enumeration(original) or "")
        ):
            return _empty_verdict(
                case,
                verdict="rejected_conflicts_code_rule",
                option_id="unknown",
                note="value_text 不是原文约束值子串",
                model=model,
                cache_hit=cache_hit,
                conflict="value_text_not_verbatim",
            )

    verdict = "unknown" if option_id == "unknown" else "chosen"
    row = {
        "schema_id": SCHEMA_VERDICT,
        "schema_version": "1.0.0",
        "case_id": case["case_id"],
        "case_fingerprint": case["case_fingerprint"],
        "case_type": case["case_type"],
        "option_id": option_id,
        "verdict": verdict,
        "evidence_refs": cited,
        "knowledge_entry_ids": list(raw.get("knowledge_entry_ids") or []),
        "note": note,
        "code_rule_conflict": None,
        "applied": False,
        "model": model,
        "cache_hit": cache_hit,
    }
    if value_text not in (None, ""):
        row["value_text"] = value_text
    patch = apply_verdict(case, row, apply=False)
    if patch.get("code_rule_conflict"):
        row["verdict"] = "rejected_conflicts_code_rule"
        row["code_rule_conflict"] = patch["code_rule_conflict"]
        row["applied"] = False
    return row


def _parse_outcome(
    outcome: SampleOutcome,
    batch_cases: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    by_id = {str(case["case_id"]): case for case in batch_cases}
    if not outcome.ok:
        verdict = (
            "provider_unavailable"
            if _is_provider_unavailable(outcome.error)
            else "refused"
        )
        note = str(outcome.error or "provider error")[:200]
        return [
            _empty_verdict(
                case,
                verdict=verdict,
                option_id="unknown",
                note=note,
                model=None,
                cache_hit=False,
            )
            for case in batch_cases
        ]
    data = outcome.response.data if outcome.response else None
    if not isinstance(data, Mapping):
        return [
            _empty_verdict(
                case,
                verdict="refused",
                option_id="unknown",
                note="输出非 JSON 对象",
                model=outcome.model,
                cache_hit=outcome.cache_hit,
            )
            for case in batch_cases
        ]
    rows_raw = data.get("verdicts")
    if not isinstance(rows_raw, list):
        return [
            _empty_verdict(
                case,
                verdict="refused",
                option_id="unknown",
                note="缺 verdicts",
                model=outcome.model,
                cache_hit=outcome.cache_hit,
            )
            for case in batch_cases
        ]
    parsed: dict[str, dict[str, Any]] = {}
    for item in rows_raw:
        if not isinstance(item, Mapping):
            continue
        case_id = str(item.get("case_id") or "")
        case = by_id.get(case_id)
        if case is None:
            continue
        parsed[case_id] = _validate_model_row(
            case,
            item,
            model=outcome.model,
            cache_hit=outcome.cache_hit,
        )
    out: list[dict[str, Any]] = []
    for case in batch_cases:
        row = parsed.get(str(case["case_id"]))
        if row is None:
            out.append(
                _empty_verdict(
                    case,
                    verdict="refused",
                    option_id="unknown",
                    note="批次未返回该案",
                    model=outcome.model,
                    cache_hit=outcome.cache_hit,
                )
            )
        else:
            out.append(row)
    return out


def _read_live_verdicts(verdict_dir: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in sorted(verdict_dir.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows


def archive_stale_verdicts(
    verdict_dir: Path, cases: Sequence[Mapping[str, Any]]
) -> int:
    """失配 verdict 移到 verdicts/.stale/，不删除。匹配行原样保留。"""

    by_id = {str(case["case_id"]): case for case in cases}
    stale_dir = verdict_dir / ".stale"
    moved = 0
    for path in sorted(verdict_dir.glob("*.jsonl")):
        if not path.is_file():
            continue
        live_lines: list[str] = []
        stale_lines: list[str] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            case = by_id.get(str(row.get("case_id") or ""))
            if (
                case is not None
                and str(row.get("case_fingerprint") or "")
                == str(case.get("case_fingerprint") or "")
            ):
                live_lines.append(line)
            else:
                stale_lines.append(line)
        if not stale_lines:
            continue
        stale_dir.mkdir(parents=True, exist_ok=True)
        dest = stale_dir / path.name
        prior = dest.read_text(encoding="utf-8") if dest.is_file() else ""
        dest.write_text(
            prior + "".join(item + "\n" for item in stale_lines), encoding="utf-8"
        )
        if live_lines:
            path.write_text(
                "".join(item + "\n" for item in live_lines), encoding="utf-8"
            )
        else:
            path.unlink()
        moved += len(stale_lines)
    return moved


def _existing_verdict(path: Path, case: Mapping[str, Any]) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if str(row.get("case_id")) != str(case["case_id"]):
            continue
        if str(row.get("case_fingerprint")) != str(case["case_fingerprint"]):
            continue
        return dict(row)
    return None


def _batch_size_for(case_type: str) -> int:
    if case_type == "notes_structure":
        return NOTES_BATCH_SIZE
    if case_type == "kz_assign":
        return KZ_BATCH_SIZE
    return CROSS_PAGE_BATCH_SIZE


def adjudicate_cases(
    cases: Sequence[Mapping[str, Any]],
    *,
    project_root: str | Path,
    use_llm: bool,
    provider: LLMProvider | None = None,
) -> dict[str, Any]:
    root = Path(project_root).expanduser().resolve()
    verdict_dir = root / "adjudication" / "verdicts"
    verdict_dir.mkdir(parents=True, exist_ok=True)
    send = [case for case in cases if case.get("send_to_model")]
    skipped = [case for case in cases if not case.get("send_to_model")]
    archived = archive_stale_verdicts(verdict_dir, cases)
    if not use_llm:
        live = _read_live_verdicts(verdict_dir)
        return {
            "status": "not_requested" if not live else "verdicts_preserved",
            "sent_count": 0,
            "skipped_count": len(skipped),
            "provider_call_count": 0,
            "cache_reuse_count": len(live),
            "stale_archived": archived,
            "verdicts": live,
            "skipped_no_assign_option": [
                str(case["case_id"])
                for case in skipped
                if case.get("skip_reason") == "skipped_no_assign_option"
            ],
        }

    if APPLY_ENABLED:
        raise RuntimeError("adjudication apply switch must stay off")

    by_type: dict[str, list[Mapping[str, Any]]] = {}
    reused: list[dict[str, Any]] = []
    reused_types: set[str] = set()
    pending_types: set[str] = set()
    pending: list[Mapping[str, Any]] = []
    for case in send:
        existing = _existing_verdict(
            verdict_dir / f"{case['case_type']}.jsonl", case
        )
        if existing is not None:
            reused.append(existing)
            reused_types.add(str(case["case_type"]))
            continue
        pending.append(case)
        pending_types.add(str(case["case_type"]))
        by_type.setdefault(str(case["case_type"]), []).append(case)

    provider = provider or LLMProvider()
    runner = LLMTaskRunner(
        provider,
        task="closed_set_adjudication",
        output_schema=OUTPUT_SCHEMA,
        sampling_attempts=1,
    )
    fresh: list[dict[str, Any]] = []
    provider_calls = 0
    errors: list[str] = []
    for case_type, group in by_type.items():
        batches = make_batches(
            group,
            batch_size=_batch_size_for(case_type),
            prompt_builder=_prompt_for,
        )
        provider_calls += len(batches)
        try:
            outcomes = runner.run(batches, order="batch_major")
        except LLMProviderError as error:
            errors.append(str(error)[:200])
            for case in group:
                fresh.append(
                    _empty_verdict(
                        case,
                        verdict="provider_unavailable",
                        option_id="unknown",
                        note=str(error)[:200],
                        model=None,
                        cache_hit=False,
                    )
                )
            continue
        for outcome in outcomes:
            fresh.extend(_parse_outcome(outcome, outcome.batch.items))
            if outcome.error:
                errors.append(str(outcome.error)[:200])

    verdicts = reused + fresh
    by_type_out: dict[str, list[dict[str, Any]]] = {}
    for row in verdicts:
        by_type_out.setdefault(str(row["case_type"]), []).append(row)
    for case_type, rows in by_type_out.items():
        if case_type in reused_types and case_type not in pending_types:
            continue
        write_jsonl(verdict_dir / f"{case_type}.jsonl", rows)

    statuses = [str(row.get("verdict")) for row in verdicts]
    if verdicts and all(item == "provider_unavailable" for item in statuses):
        status = "provider_unavailable"
    else:
        status = "completed"
    return {
        "status": status,
        "sent_count": len(send),
        "skipped_count": len(skipped),
        "provider_call_count": provider_calls,
        "cache_reuse_count": len(reused),
        "stale_archived": archived,
        "verdicts": verdicts,
        "errors": errors[:12],
        "skipped_no_assign_option": [
            str(case["case_id"])
            for case in skipped
            if case.get("skip_reason") == "skipped_no_assign_option"
        ],
        "model": getattr(provider, "model", None),
    }
