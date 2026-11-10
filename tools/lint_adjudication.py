#!/usr/bin/env python3
"""核验官：只读检查裁决案件包与 verdict（蓝图 §2.5）。"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cdm_ir.adjudication.fingerprint import case_fingerprint  # noqa: E402
from cdm_ir.adjudication.applicator import assign_mark  # noqa: E402
from cdm_ir.adjudication.cases import leading_enumeration  # noqa: E402
from cdm_ir.adjudication.knowledge import excerpt_path, excerpt_text  # noqa: E402
from cdm_ir.core.io import read_jsonl  # noqa: E402

SOURCE_RECORD_RE = re.compile(r"^source-record:libredwg:[0-9a-f]+:[0-9A-Fa-f]+$")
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
KZ_CLOSED = frozenset(
    {"assign:KZ1", "assign:KZ2", "assign:KZ3", "assign:KZ4", "not_kz", "unknown"}
)
CROSS_CLOSED = frozenset({"consistent", "section_conflict", "unknown"})
NOTES_CLOSED = frozenset({"accept_structured", "not_a_rule", "unknown"})
TYPE_CLOSED = {
    "kz_assign": KZ_CLOSED,
    "cross_page_reconcile": CROSS_CLOSED,
    "notes_structure": NOTES_CLOSED,
}


def _fail(errors: list[str], message: str) -> None:
    errors.append(message)


def _walk_forbidden(payload: Any, loc: str, errors: list[str]) -> None:
    if isinstance(payload, Mapping):
        for key, value in payload.items():
            if str(key) in FORBIDDEN_KEYS:
                _fail(errors, f"{loc} 含禁止字段 {key}")
            _walk_forbidden(value, f"{loc}.{key}", errors)
    elif isinstance(payload, list):
        if len(payload) in {2, 3} and all(
            isinstance(item, (int, float)) and not isinstance(item, bool)
            for item in payload
        ):
            _fail(errors, f"{loc} 含裸坐标数组 {payload}")
            return
        for index, item in enumerate(payload):
            _walk_forbidden(item, f"{loc}[{index}]", errors)


def _load_cases(root: Path) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    index = root / "adjudication" / "cases" / "manifest.jsonl"
    for row in read_jsonl(index):
        path = root / str(row.get("path") or "")
        if not path.is_file():
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        found[str(payload.get("case_id") or row.get("case_id"))] = payload
    return found


def _quoted_corpus(case: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for item in case.get("evidence") or []:
        if isinstance(item, Mapping):
            if item.get("quoted_text"):
                parts.append(str(item["quoted_text"]))
            facts = item.get("facts") if isinstance(item.get("facts"), Mapping) else {}
            for value in facts.values():
                if value is not None:
                    parts.append(str(value))
    for option in case.get("options") or []:
        if isinstance(option, Mapping):
            parts.append(str(option.get("option_id") or ""))
            parts.append(str(option.get("label") or ""))
    parts.append(str(case.get("original_text") or ""))
    return "\n".join(parts)


def lint_cases(root: Path, errors: list[str]) -> dict[str, dict[str, Any]]:
    cases = _load_cases(root)
    if not cases:
        return cases
    for case_id, case in cases.items():
        loc = f"case {case_id}"
        expected = case_fingerprint(case)
        if str(case.get("case_fingerprint") or "") != expected:
            _fail(errors, f"{loc} case_fingerprint 不一致")
        options = [
            str(item.get("option_id"))
            for item in case.get("options") or []
            if isinstance(item, Mapping)
        ]
        if not options:
            _fail(errors, f"{loc} options 为空")
        closed = TYPE_CLOSED.get(str(case.get("case_type") or ""))
        if closed and any(item not in closed for item in options):
            _fail(errors, f"{loc} options 超出闭集 {options}")
        allowed = [str(item) for item in case.get("allowed_evidence_refs") or []]
        if any(not SOURCE_RECORD_RE.match(item) for item in allowed):
            _fail(errors, f"{loc} allowed_evidence_refs 含非规范键")
        evidence_refs = [
            str(item.get("ref"))
            for item in case.get("evidence") or []
            if isinstance(item, Mapping)
        ]
        if any(ref not in allowed for ref in evidence_refs if SOURCE_RECORD_RE.match(ref)):
            _fail(errors, f"{loc} evidence.ref 不在 allowed")
        excerpts = (case.get("knowledge_card") or {}).get("excerpts") or {}
        if not excerpts:
            _fail(errors, f"{loc} 缺知识卡摘录")
        discipline = str(case.get("discipline") or "")
        foreign = {
            "structure": "/architecture/",
            "architecture": "/structure/",
        }
        excerpt_items = excerpts.items() if isinstance(excerpts, Mapping) else []
        for entry_id, body in excerpt_items:
            text = excerpt_text(body)
            source = excerpt_path(body)
            if not text:
                _fail(errors, f"{loc} 摘录 {entry_id} 无正文")
            if not source:
                _fail(errors, f"{loc} 摘录 {entry_id} 未注明来源路径")
            marker = foreign.get(discipline)
            if marker and marker in source.replace("\\", "/"):
                _fail(errors, f"{loc} 摘录 {entry_id} 串入他专业卡 {source}")
            if (
                entry_id == "1.2.schedule_not_on_plan"
                and discipline == "structure"
                and "门窗表" in text
            ):
                _fail(errors, f"{loc} 结构案摘录了建筑门窗表句")
        if case.get("case_type") == "notes_structure":
            original = str(case.get("original_text") or "")
            head = leading_enumeration(original)
            for token in case.get("allowed_value_texts") or []:
                text = str(token)
                if text not in original:
                    _fail(errors, f"{loc} allowed_value_texts 非原文子串 {token}")
                if head and text == head:
                    _fail(errors, f"{loc} allowed_value_texts 含条款首部序号 {token}")
        _walk_forbidden(
            {key: value for key, value in case.items() if key not in {"evidence", "subject"}},
            loc,
            errors,
        )
    return cases


def lint_verdicts(
    root: Path,
    cases: Mapping[str, Mapping[str, Any]],
    errors: list[str],
) -> None:
    folder = root / "adjudication" / "verdicts"
    if not folder.is_dir():
        return
    seen_bytes: dict[str, str] = {}
    for path in sorted(folder.glob("*.jsonl")):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            row = json.loads(line)
            loc = f"{path.name}:{lineno}"
            case_id = str(row.get("case_id") or "")
            case = cases.get(case_id)
            if case is None:
                _fail(errors, f"{loc} 找不到案件 {case_id}")
                continue
            if str(row.get("case_fingerprint") or "") != str(case.get("case_fingerprint")):
                _fail(errors, f"{loc} case_fingerprint 与案件不一致")
            options = {
                str(item.get("option_id"))
                for item in case.get("options") or []
                if isinstance(item, Mapping)
            }
            option_id = str(row.get("option_id") or "")
            if option_id not in options:
                _fail(errors, f"{loc} option_id 不在闭集 {option_id}")
            allowed = set(case.get("allowed_evidence_refs") or [])
            for ref in row.get("evidence_refs") or []:
                text = str(ref)
                if text not in allowed:
                    _fail(errors, f"{loc} evidence_ref 超出 allowed {text}")
                if not SOURCE_RECORD_RE.match(text):
                    _fail(errors, f"{loc} evidence_ref 非规范键 {text}")
            mark = assign_mark(option_id)
            if mark:
                corpus = _quoted_corpus(case)
                if mark not in corpus:
                    _fail(errors, f"{loc} mark {mark} 未出现在 evidence/options")
            if row.get("case_type") == "notes_structure":
                original = str(case.get("original_text") or "")
                value_text = row.get("value_text")
                if row.get("option_id") == "accept_structured":
                    head = leading_enumeration(original)
                    if value_text not in (None, ""):
                        text = str(value_text)
                        allowed_values = [
                            str(item) for item in case.get("allowed_value_texts") or []
                        ]
                        if text not in original:
                            _fail(errors, f"{loc} value_text 非原文子串")
                        if text not in allowed_values:
                            _fail(errors, f"{loc} value_text 不在 allowed_value_texts")
                        if head and text == head:
                            _fail(errors, f"{loc} value_text 是条款首部序号 {text}")
            _walk_forbidden(row, loc, errors)
            if row.get("applied") and row.get("code_rule_conflict"):
                _fail(errors, f"{loc} applied=true 且 code_rule_conflict 非空")
            key = str(row.get("case_fingerprint") or "")
            if key in seen_bytes and seen_bytes[key] != line:
                _fail(errors, f"{loc} 同 case_fingerprint 裁决字节不一致")
            seen_bytes[key] = line


def lint_root(root: Path, errors: list[str]) -> None:
    adj = root / "adjudication"
    if not adj.is_dir():
        return
    cases = lint_cases(root, errors)
    lint_verdicts(root, cases, errors)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", action="append", required=True)
    args = parser.parse_args(list(argv) if argv is not None else None)
    errors: list[str] = []
    for raw in args.root:
        lint_root(Path(raw).expanduser().resolve(), errors)
    if errors:
        print(f"lint_adjudication: FAIL ({len(errors)})", file=sys.stderr)
        for item in errors[:80]:
            print(f"  - {item}", file=sys.stderr)
        if len(errors) > 80:
            print(f"  … 另有 {len(errors) - 80} 条", file=sys.stderr)
        return 1
    print("lint_adjudication: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
