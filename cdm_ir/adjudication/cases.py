"""首批三通道案件生成器：KZ 指派、跨页对账、说明页结构化。"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.core.io import read_jsonl, write_json, write_jsonl
from cdm_ir.evidence.compat import sha256_file, write_artifact_manifest
from cdm_ir.reading.common import canonical_source_record_id
from cdm_ir.reading.entity_refs import load_document_source_index
from cdm_ir.reading.notes import _filter_candidates

from .fingerprint import attach_fingerprint
from .knowledge import knowledge_card_block, missing_entries

SCHEMA_CASE = "cdm.adjudication_case/1.0.0"
KZ_MARKS = ("KZ1", "KZ2", "KZ3", "KZ4")
SOURCE_RECORD_RE = re.compile(r"^source-record:libredwg:[0-9a-f]+:[0-9A-Fa-f]+$")
VALUE_TEXT_TOKEN_RE = re.compile(
    r"(?:HRB\d{3}|HPB\d{3}|[CM]U?\d{2}|P\d|[一二三四]级|\d+(?:\.\d+)?)"
)
# 条文首部枚举号：8.1 / 9.5.10 / 1.2施工 / 2.混凝土 / 2 处理 / 1)
# 后面接空白、结尾或汉字才算条号；2.800m、3.0h 因后接拉丁单位而不算。
LEADING_ENUM_RE = re.compile(
    r"^\s*(?P<head>"
    r"\d+(?:\.\d+){1,3}(?=\s|$|[\u4e00-\u9fff])"
    r"|\d+(?=\.[\u4e00-\u9fff])"
    r"|\d+[)）]"
    r"|\d+(?=\s+[\u4e00-\u9fff])"
    r")"
)
# 正文里的层级引用（按9.4.6表 / 第7.1.3条 / 三节号 11.10.1），不是约束值。
HIER_REF_RE = re.compile(
    r"(?:"
    r"\d+(?:\.\d+){2,}"
    r"|(?:按|第|见)\d+(?:\.\d+)+"
    r"|\d+(?:\.\d+)+(?:表|条|款|节|章|项)"
    r")"
)
HATCH_SIZE = 200.0
OUTPUT_CONTRACT = {
    "must_choose_one_option_id": True,
    "must_cite_evidence_refs": True,
    "forbid_new_geometry": True,
    "forbid_new_numbers": True,
    "forbid_new_marks": True,
}

SKIP_REASON_NO_ASSIGN = "skipped_no_assign_option"


def _fmt_num(value: Any) -> str | None:
    if value is None:
        return None
    number = float(value)
    if number.is_integer():
        return str(int(number))
    return str(value)


def profile_fact(profile: Mapping[str, Any] | None) -> str | None:
    if not isinstance(profile, Mapping):
        return None
    kind = str(profile.get("kind") or "unknown")
    width = _fmt_num(profile.get("width"))
    depth = _fmt_num(profile.get("depth"))
    if width is None and depth is None:
        diameter = _fmt_num(profile.get("diameter"))
        return f"{kind} D={diameter}" if diameter else kind
    return f"{kind} {width or '?'}x{depth or '?'}"


def is_hatch_construction(profile: Mapping[str, Any] | None) -> bool:
    """Q2：200×200 涂黑不出 assign。不是「截面必须等于柱表」的硬条件。"""

    if not isinstance(profile, Mapping):
        return False
    try:
        width = float(profile.get("width"))
        depth = float(profile.get("depth"))
    except (TypeError, ValueError):
        return False
    return abs(width - HATCH_SIZE) < 0.51 and abs(depth - HATCH_SIZE) < 0.51


def _mark_of(candidate: Mapping[str, Any]) -> str | None:
    marks = candidate.get("member_mark_candidates") or []
    if not marks:
        return None
    value = marks[0].get("value") if isinstance(marks[0], Mapping) else None
    text = str(value or "").strip()
    return text or None


def _intersection_of(candidate: Mapping[str, Any]) -> str | None:
    grid = candidate.get("grid_location_candidate") or {}
    ref = grid.get("intersection_ref") if isinstance(grid, Mapping) else None
    text = str(ref or "").strip()
    return text or None


def _intersection_short(ref: str | None) -> str | None:
    if not ref:
        return None
    return str(ref).rsplit(":", 1)[-1]


def _revision_of(source_record_id: str) -> str | None:
    if not SOURCE_RECORD_RE.match(source_record_id):
        return None
    return source_record_id.split(":")[2]


def _canonical_ref(raw: Any, *, revision: str | None, handle: Any = None) -> str | None:
    if isinstance(raw, str) and SOURCE_RECORD_RE.match(raw):
        return raw
    found = canonical_source_record_id(raw, handle=handle, revision=revision)
    if found and SOURCE_RECORD_RE.match(found):
        return found
    if isinstance(raw, str) and revision and re.fullmatch(r"[0-9A-Fa-f]+", raw):
        return f"source-record:libredwg:{revision}:{raw.upper()}"
    if handle and revision:
        text = str(handle).strip()
        if re.fullmatch(r"[0-9A-Fa-f]+", text):
            return f"source-record:libredwg:{revision}:{text.upper()}"
    return None


def _load_page_candidates(path: Path) -> list[tuple[str, dict[str, Any]]]:
    rows: list[tuple[str, dict[str, Any]]] = []
    if not path.is_file():
        return rows
    for page in read_jsonl(path):
        drawing = str(page.get("drawing_number") or "").upper()
        for item in page.get("candidates") or []:
            if isinstance(item, dict):
                rows.append((drawing, item))
    return rows


def _option(option_id: str, label: str, **extra: Any) -> dict[str, Any]:
    payload = {"option_id": option_id, "label": label}
    payload.update(extra)
    return payload


def _base_case(
    *,
    case_id: str,
    case_type: str,
    discipline: str,
    drawing_numbers: Sequence[str],
    code_rule_ids: Sequence[str],
    subject: Mapping[str, Any],
    evidence: Sequence[Mapping[str, Any]],
    options: Sequence[Mapping[str, Any]],
    code_status_quo: Mapping[str, Any],
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    missing = missing_entries(case_type, discipline=discipline)
    if missing:
        raise RuntimeError(f"knowledge card missing entries for {case_type}: {missing}")
    allowed = []
    for item in evidence:
        refs = [str(item.get("ref") or "")]
        facts = item.get("facts") if isinstance(item.get("facts"), Mapping) else {}
        refs.extend(str(extra) for extra in (facts.get("cell_refs") or []))
        for ref in refs:
            if SOURCE_RECORD_RE.match(ref) and ref not in allowed:
                allowed.append(ref)
    payload: dict[str, Any] = {
        "schema_id": SCHEMA_CASE,
        "schema_version": "1.0.0",
        "case_id": case_id,
        "case_type": case_type,
        "discipline": discipline,
        "drawing_numbers": list(drawing_numbers),
        "code_rule_ids": list(code_rule_ids),
        "knowledge_card": knowledge_card_block(case_type, discipline=discipline),
        "subject": dict(subject),
        "allowed_evidence_refs": allowed,
        "evidence": [dict(item) for item in evidence],
        "options": [dict(item) for item in options],
        "output_contract": dict(OUTPUT_CONTRACT),
        "code_status_quo": dict(code_status_quo),
    }
    if extra:
        payload.update(dict(extra))
    return attach_fingerprint(payload)


def _case_id(kind: str, *parts: str) -> str:
    token = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]
    return f"adj:{kind}:{token}"


def _case_edge_id(case: Mapping[str, Any], project_root: Path) -> str:
    from cdm_ir.assembly.harvest import _revision_key, edge_id_for_adjudication_case

    return edge_id_for_adjudication_case(case, revision=_revision_key(project_root))


def generate_kz_cases(project_root: Path) -> list[dict[str, Any]]:
    columns = _load_page_candidates(
        project_root / "components" / "column_extractor" / "observations.jsonl"
    )
    seated: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    unlabeled: list[tuple[str, dict[str, Any]]] = []
    for drawing, candidate in columns:
        mark = _mark_of(candidate)
        if mark in KZ_MARKS:
            ref = _intersection_of(candidate)
            if ref:
                seated[ref].append((drawing, candidate))
            continue
        unlabeled.append((drawing, candidate))

    table = _load_w01_column_table(project_root)
    cases: list[dict[str, Any]] = []
    for drawing, candidate in unlabeled:
        source = str(candidate.get("source_record_id") or "")
        if not SOURCE_RECORD_RE.match(source):
            continue
        revision = _revision_of(source)
        intersection = _intersection_of(candidate)
        hits = seated.get(intersection or "") or []
        unique_hit = hits[0] if len(hits) == 1 else None
        profile = candidate.get("profile_candidate") or {}
        hatch = is_hatch_construction(profile if isinstance(profile, Mapping) else None)
        assign_mark = None
        if unique_hit is not None and not hatch:
            assign_mark = _mark_of(unique_hit[1])
            if assign_mark not in KZ_MARKS:
                assign_mark = None

        options = []
        if assign_mark:
            options.append(
                _option(f"assign:{assign_mark}", f"指派为 {assign_mark}（同轴交 W01 对象端）")
            )
        options.extend(
            [
                _option("not_kz", "不是框架柱（构造/暗柱/涂黑填充）"),
                _option("unknown", "证据不足"),
            ]
        )

        evidence: list[dict[str, Any]] = [
            {
                "ref": source,
                "role": "b01_column_profile",
                "quoted_text": None,
                "facts": {
                    "profile": profile_fact(profile if isinstance(profile, Mapping) else None),
                    "grid_intersection": _intersection_short(intersection),
                    "drawing_number": drawing,
                },
            }
        ]
        if unique_hit is not None:
            w_drawing, w_col = unique_hit
            w_source = str(w_col.get("source_record_id") or "")
            w_profile = w_col.get("profile_candidate") or {}
            w_mark = _mark_of(w_col)
            if SOURCE_RECORD_RE.match(w_source):
                evidence.append(
                    {
                        "ref": w_source,
                        "role": "w01_seated_column",
                        "quoted_text": w_mark,
                        "facts": {
                            "profile": profile_fact(
                                w_profile if isinstance(w_profile, Mapping) else None
                            ),
                            "member_mark": w_mark,
                            "grid_intersection": _intersection_short(intersection),
                            "drawing_number": w_drawing,
                        },
                    }
                )
            for ref in (w_col.get("member_mark_candidates") or [{}])[0].get("evidence_refs") or []:
                canon = _canonical_ref(ref, revision=revision)
                if canon and canon not in {item["ref"] for item in evidence}:
                    evidence.append(
                        {
                            "ref": canon,
                            "role": "w01_object_end_mark",
                            "quoted_text": w_mark,
                            "facts": {"member_mark": w_mark},
                        }
                    )
            row_text, row_refs = _table_row_for_mark(table, w_mark, revision=revision)
            if row_text and row_refs:
                evidence.append(
                    {
                        "ref": row_refs[0],
                        "role": "w01_column_schedule_row",
                        "quoted_text": row_text,
                        "facts": {
                            "column_mark": w_mark,
                            "table_drawing_number": "W01",
                            "cell_refs": list(row_refs),
                        },
                    }
                )

        group_id = str(candidate.get("candidate_group_id") or "")
        suffix = group_id.rsplit(":", 1)[-1] if group_id else source[-16:]
        drawings = [drawing]
        if unique_hit is not None and unique_hit[0] not in drawings:
            drawings.append(unique_hit[0])
        send = any(str(opt["option_id"]).startswith("assign:") for opt in options)
        case = _base_case(
            case_id=f"adj:kz_assign:{suffix}",
            case_type="kz_assign",
            discipline="structure",
            drawing_numbers=drawings,
            code_rule_ids=("annotation_polarity", "paper_symbol"),
            subject={
                "kind": "column",
                "source_record_id": source,
                "occurrence_id": candidate.get("occurrence_id"),
                "candidate_group_ref": group_id,
                "label_assignment_ref": candidate.get("label_assignment_ref"),
            },
            evidence=evidence,
            options=options,
            code_status_quo={
                "label_assignment_status": candidate.get("label_assignment_status"),
                "member_mark": _mark_of(candidate),
            },
            extra={
                "send_to_model": send,
                "skip_reason": None if send else SKIP_REASON_NO_ASSIGN,
            },
        )
        case["subject"]["edge_id"] = _case_edge_id(case, project_root)
        cases.append(case)
    return cases


def _load_w01_column_table(project_root: Path) -> dict[str, Any] | None:
    path = project_root / "components" / "table_extractor" / "observations.jsonl"
    for page in read_jsonl(path):
        if str(page.get("drawing_number") or "").upper() != "W01":
            continue
        for table in page.get("tables") or []:
            if int(table.get("row_count") or 0) == 8 and int(table.get("col_count") or 0) == 10:
                cells = table.get("cells") or []
                if len(cells) >= 70:
                    return {
                        "page_source_record_id": page.get("source_record_id"),
                        "cells": cells,
                        "evidence_refs": table.get("evidence_refs") or page.get("evidence_refs") or [],
                    }
    return None


def _table_row_for_mark(
    table: Mapping[str, Any] | None,
    mark: str | None,
    *,
    revision: str | None,
) -> tuple[str | None, list[str]]:
    if not table or not mark:
        return None, []
    cells = list(table.get("cells") or [])
    name_cell = next(
        (
            cell
            for cell in cells
            if str(cell.get("text") or "").strip() == mark
        ),
        None,
    )
    if not isinstance(name_cell, Mapping):
        return None, []
    name_row = name_cell.get("row")
    try:
        name_row_i = int(name_row)
    except (TypeError, ValueError):
        name_row_i = None
    rows = {name_row_i, (name_row_i - 1) if name_row_i is not None else None}
    texts: list[str] = []
    refs: list[str] = []
    for cell in cells:
        if cell.get("row") not in rows:
            continue
        text = str(cell.get("text") or "").strip()
        if text:
            texts.append(text)
        canon = _canonical_ref(
            cell.get("source_record_id"),
            revision=revision,
            handle=cell.get("handle"),
        )
        if canon and canon not in refs:
            refs.append(canon)
    quoted = " | ".join(texts) if texts else None
    return quoted, refs


def documents_column_schedule_gap(project_root: Path) -> dict[str, Any]:
    path = project_root / "documents" / "tables.jsonl"
    w01 = 0
    total = 0
    for row in read_jsonl(path):
        total += 1
        ctx = row.get("document_context") or {}
        drawing = str(ctx.get("drawing_number") or row.get("drawing_number") or "")
        if drawing.upper() == "W01":
            w01 += 1
    return {
        "documents_tables_total": total,
        "documents_tables_w01": w01,
        "note": "W01 柱表不在 documents/tables.jsonl；生成器直读 table_extractor 72 格表。",
    }


def generate_cross_page_cases(project_root: Path) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    sources = (
        ("beam", project_root / "components" / "beam_extractor" / "observations.jsonl"),
        ("slab", project_root / "components" / "slab_extractor" / "observations.jsonl"),
        ("column", project_root / "components" / "column_extractor" / "observations.jsonl"),
    )
    for kind, path in sources:
        for drawing, candidate in _load_page_candidates(path):
            mark = _mark_of(candidate)
            if not mark:
                continue
            if kind == "column" and mark not in KZ_MARKS:
                continue
            grouped[(kind, mark)].append((drawing, candidate))

    cases: list[dict[str, Any]] = []
    for (kind, mark), members in sorted(grouped.items()):
        drawings = sorted({drawing for drawing, _ in members})
        if len(drawings) < 2:
            continue
        evidence: list[dict[str, Any]] = []
        for drawing, candidate in members:
            source = str(candidate.get("source_record_id") or "")
            if not SOURCE_RECORD_RE.match(source):
                continue
            profile = candidate.get("profile_candidate") or {}
            marks = candidate.get("member_mark_candidates") or []
            quoted = marks[0].get("value") if marks else mark
            evidence.append(
                {
                    "ref": source,
                    "role": f"{kind}_member",
                    "quoted_text": quoted,
                    "facts": {
                        "member_mark": mark,
                        "profile": profile_fact(profile if isinstance(profile, Mapping) else None),
                        "drawing_number": drawing,
                    },
                }
            )
            revision = _revision_of(source)
            for ref in (marks[0].get("evidence_refs") if marks else None) or []:
                canon = _canonical_ref(ref, revision=revision)
                if canon and canon not in {item["ref"] for item in evidence}:
                    evidence.append(
                        {
                            "ref": canon,
                            "role": "object_end_mark",
                            "quoted_text": mark,
                            "facts": {"member_mark": mark, "drawing_number": drawing},
                        }
                    )
        if len({item["facts"].get("drawing_number") for item in evidence if item.get("role", "").endswith("_member")}) < 2:
            continue
        cases.append(
            _base_case(
                case_id=_case_id("cross_page_reconcile", kind, mark, *drawings),
                case_type="cross_page_reconcile",
                discipline="structure",
                drawing_numbers=drawings,
                code_rule_ids=("slab_identity", "beam_band"),
                subject={"kind": kind, "member_mark": mark},
                evidence=evidence,
                options=[
                    _option("consistent", "跨页同号截面/厚度原文对得上"),
                    _option("section_conflict", "跨页同号冲突，只记冲突不改几何"),
                    _option("unknown", "证据不足"),
                ],
                code_status_quo={"member_mark": mark, "pages": drawings},
                extra={"send_to_model": True, "skip_reason": None},
            )
        )
        cases[-1]["subject"]["edge_id"] = _case_edge_id(cases[-1], project_root)
    return cases


def leading_enumeration(original_text: str) -> str | None:
    """条文首部枚举号。判据是位置与形态，不是长度。"""

    match = LEADING_ENUM_RE.match(original_text or "")
    if match is None:
        return None
    return match.group("head")


def _excluded_enum_spans(original_text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    head = LEADING_ENUM_RE.match(original_text)
    if head is not None:
        spans.append(head.span("head"))
    for match in HIER_REF_RE.finditer(original_text):
        spans.append(match.span())
    return spans


def _overlaps_excluded(start: int, end: int, spans: Sequence[tuple[int, int]]) -> bool:
    return any(start < stop and end > begin for begin, stop in spans)


def allowed_value_texts(original_text: str) -> list[str]:
    """约束值 token。排除条文首部枚举号与层级引用编号，保留 C30 / 25 / 4.600 等。"""

    excluded = _excluded_enum_spans(original_text)
    found: list[str] = []
    for match in VALUE_TEXT_TOKEN_RE.finditer(original_text):
        if _overlaps_excluded(match.start(), match.end(), excluded):
            continue
        token = match.group(0)
        if token not in found:
            found.append(token)
    return found


def generate_notes_cases(project_root: Path, *, discipline: str) -> list[dict[str, Any]]:
    documents_dir = project_root / "documents"
    items = read_jsonl(documents_dir / "note_items.jsonl")
    if not items:
        return []
    index = load_document_source_index(documents_dir)
    candidates = _filter_candidates(items, document_index=index)
    notes_path = project_root / "knowledge" / "notes_rules.json"
    validated: set[str] = set()
    if notes_path.is_file():
        payload = json.loads(notes_path.read_text(encoding="utf-8"))
        for rule in payload.get("rules") or []:
            if isinstance(rule, Mapping) and rule.get("state") == "validated":
                validated.add(str(rule.get("rule_id") or ""))
    by_id = {str(item.get("observation_id") or ""): item for item in items}
    cases: list[dict[str, Any]] = []
    for candidate in candidates:
        rule_id = str(candidate.get("rule_id") or "")
        if rule_id in validated:
            continue
        record = by_id.get(rule_id) or {}
        original = str(record.get("original_text") or candidate.get("text") or "")
        refs = [
            ref
            for ref in (candidate.get("evidence_refs") or [])
            if SOURCE_RECORD_RE.match(str(ref))
        ]
        if not refs:
            continue
        allowed_values = allowed_value_texts(original)
        evidence = [
            {
                "ref": refs[0],
                "role": "note_item",
                "quoted_text": original,
                "facts": {
                    "drawing_number": candidate.get("drawing_number"),
                    "rule_id": rule_id,
                },
            }
        ]
        for extra in refs[1:]:
            evidence.append(
                {
                    "ref": extra,
                    "role": "note_item_support",
                    "quoted_text": original,
                    "facts": {"rule_id": rule_id},
                }
            )
        cases.append(
            _base_case(
                case_id=_case_id("notes_structure", rule_id),
                case_type="notes_structure",
                discipline=discipline,
                drawing_numbers=[str(candidate.get("drawing_number") or "")],
                code_rule_ids=(),
                subject={
                    "kind": "note_item",
                    "source_record_id": refs[0],
                    "rule_id": rule_id,
                },
                evidence=evidence,
                options=[
                    _option(
                        "accept_structured",
                        "接受结构化（value_text 必须是原文子串）",
                        allowed_value_texts=allowed_values,
                    ),
                    _option("not_a_rule", "不是约束条款（目录/图名/无约束叙述）"),
                    _option("unknown", "证据不足"),
                ],
                code_status_quo={
                    "notes_state": "unvalidated_candidate",
                    "validated": False,
                },
                extra={
                    "send_to_model": True,
                    "skip_reason": None,
                    "allowed_value_texts": allowed_values,
                    "original_text": original,
                },
            )
        )
    return cases


def generate_project_cases(
    project_root: str | Path,
    *,
    disciplines: Sequence[str] = ("structure",),
) -> list[dict[str, Any]]:
    root = Path(project_root).expanduser().resolve()
    discipline = disciplines[0] if disciplines else "structure"
    cases: list[dict[str, Any]] = []
    if discipline == "structure":
        cases.extend(generate_kz_cases(root))
        cases.extend(generate_cross_page_cases(root))
    cases.extend(generate_notes_cases(root, discipline=discipline))
    return cases


def write_cases(
    project_root: str | Path,
    cases: Sequence[Mapping[str, Any]],
    *,
    extra_manifest: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    root = Path(project_root).expanduser().resolve()
    cases_root = root / "adjudication" / "cases"
    if cases_root.exists():
        for path in cases_root.rglob("*.json"):
            if path.name != "manifest.json":
                path.unlink()
        manifest_index = cases_root / "manifest.jsonl"
        if manifest_index.is_file():
            manifest_index.unlink()
    rows: list[dict[str, Any]] = []
    for case in cases:
        case_type = str(case["case_type"])
        folder = cases_root / case_type
        folder.mkdir(parents=True, exist_ok=True)
        filename = str(case["case_id"]).replace(":", "_") + ".json"
        path = folder / filename
        write_json(path, case)
        rows.append(
            {
                "case_id": case["case_id"],
                "case_type": case_type,
                "case_fingerprint": case["case_fingerprint"],
                "send_to_model": bool(case.get("send_to_model")),
                "skip_reason": case.get("skip_reason"),
                "path": str(path.relative_to(root)),
            }
        )
    cases_root.mkdir(parents=True, exist_ok=True)
    write_jsonl(cases_root / "manifest.jsonl", rows)
    return {"case_count": len(rows), "index": rows}


def load_cases(project_root: str | Path) -> list[dict[str, Any]]:
    root = Path(project_root).expanduser().resolve()
    index = read_jsonl(root / "adjudication" / "cases" / "manifest.jsonl")
    cases: list[dict[str, Any]] = []
    for row in index:
        path = root / str(row.get("path") or "")
        if path.is_file():
            cases.append(json.loads(path.read_text(encoding="utf-8")))
    return cases
