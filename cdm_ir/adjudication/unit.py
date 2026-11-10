"""管线单元：生成案件，可选调用裁决，写回开关保持关闭。"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.core.io import write_json
from cdm_ir.evidence.compat import write_artifact_manifest

from .applicator import APPLY_ENABLED, apply_verdicts
from .cases import (
    documents_column_schedule_gap,
    generate_project_cases,
    load_cases,
    write_cases,
)
from .runner import adjudicate_cases

GAPS = {
    "index_bubble_promote": "波⑪不出案、不调用；黄金 121 不动。",
    "paper_diameter_review": "波⑪不出案。",
    "wall_leaf_ambiguous": "战役四，本波不碰 1117。",
    "window_hint_gap": "次批；不以提示窗 21 改黄金。",
    "column_section_cross_page": (
        "B01 大柱 600×600 与 W01 柱表 400×600 跨页截面矛盾，"
        "11 案 unknown，后续是否允许 assign 待指挥官专案。"
    ),
    "shared_handle_54C00": "L2 与 KL3 共用句柄 54C00；本波不改梁提取，只登记。",
}


def _consumed(project_root: Path) -> dict[str, str]:
    mapping = {
        "column_extractor": project_root / "components" / "column_extractor" / "manifest.json",
        "beam_extractor": project_root / "components" / "beam_extractor" / "manifest.json",
        "slab_extractor": project_root / "components" / "slab_extractor" / "manifest.json",
        "table_extractor": project_root / "components" / "table_extractor" / "manifest.json",
        "knowledge": project_root / "knowledge" / "manifest.json",
        "documents": project_root / "documents" / "manifest.json",
        "spatial_observations": project_root / "spatial-observations" / "manifest.json",
        "presenter_view": project_root / "presenter-view" / "manifest.json",
    }
    found: dict[str, str] = {}
    for key, path in mapping.items():
        if not path.is_file():
            continue
        try:
            import json

            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        digest = payload.get("artifact_fingerprint")
        if digest:
            found[key] = str(digest)
    return found


def run_llm_adjudication(
    project_root: str | Path,
    *,
    use_llm: bool,
    disciplines: Sequence[str] = ("structure",),
) -> dict[str, Any]:
    if APPLY_ENABLED:
        raise RuntimeError("adjudication write-back must stay off")
    root = Path(project_root).expanduser().resolve()
    cases = generate_project_cases(root, disciplines=disciplines)
    write_cases(root, cases)
    result = adjudicate_cases(cases, project_root=root, use_llm=use_llm)
    apply_verdicts(
        {str(case["case_id"]): case for case in cases},
        list(result.get("verdicts") or []),
        apply=False,
    )
    counts = Counter(str(case.get("case_type")) for case in cases)
    send_counts = Counter(
        str(case.get("case_type")) for case in cases if case.get("send_to_model")
    )
    verdict_counts = Counter(
        str(row.get("verdict")) for row in (result.get("verdicts") or [])
    )
    extra = {
        "status": result.get("status"),
        "case_count": len(cases),
        "sent_count": result.get("sent_count"),
        "skipped_count": result.get("skipped_count"),
        "provider_call_count": result.get("provider_call_count"),
        "cache_reuse_count": result.get("cache_reuse_count"),
        "stale_archived": result.get("stale_archived"),
        "case_counts": dict(counts),
        "sent_counts": dict(send_counts),
        "verdict_counts": dict(verdict_counts),
        "skipped_no_assign_option": result.get("skipped_no_assign_option") or [],
        "gaps": {
            **GAPS,
            "documents_column_schedule": documents_column_schedule_gap(root),
        },
        "apply_enabled": False,
        "model": result.get("model"),
        "errors": result.get("errors") or [],
    }
    cases_index = root / "adjudication" / "cases" / "manifest.jsonl"
    write_artifact_manifest(
        root / "adjudication" / "manifest.json",
        extractor_id="llm_adjudication",
        schema_ids=["cdm.adjudication_case/1.0.0", "cdm.adjudication/1.0.0"],
        artifact_path=cases_index if cases_index.is_file() else None,
        consumed=_consumed(root),
        extra=extra,
    )
    payload = json_load_manifest(root / "adjudication" / "manifest.json")
    return payload


def json_load_manifest(path: Path) -> dict[str, Any]:
    import json

    return json.loads(path.read_text(encoding="utf-8"))
