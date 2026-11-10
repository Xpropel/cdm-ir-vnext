"""平法标注解读 parse_pingfa_annotation（通道A · 教 LLM 读图旗舰任务）。

三层范式（docs/discuss.md 7.2）：
1. 教语法——知识卡 ``knowledge_cards/平法-梁.md``（提示资产，语法规则只在卡里）；
2. 教程序——四步决策程序（判类型→切段→逐段归位→不认识进 unparsed_segments）；
3. 三道防伪（确定性代码）——逐字数字校验、反向重组校验（解析结果按平法
   语法拼回原文做归一化比对）、跨表交叉校验（同名构件截面/跨数比对）。

候选收集是确定性的：平面组来自标注提取器已经拼好的行栈
（``components/annotation_extractor/observations.jsonl``），读图层不再
自己捞字、不再按 bbox 重聚。柱表结构化行（structured_tables.json）
仍走表格通道。LLM 每批解析 15–20 条候选，两次采样一致性合并。
主链字段 mark/span_count/section_mm 解不出的集中标注整条
state=unresolved，细节字段尽力、解不出原文保留，不美化。
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.llm import LLMProvider
from cdm_ir.llm.task_runner import (
    LLMTaskRunner,
    build_prompt_envelope,
    make_batches,
    standard_llm_meta,
)

from cdm_ir.bindings.span_supports import parse_mark_span_text

from .cad_escapes import (
    GRADE_CANON,
    GRADE_CHAR_CANON,
    GRADE_ESCAPE_RE,
    canonical_text,
)
from .common import digest, read_jsonl, write_json
from .schedules import load_structured_tables


PROJECT_ROOT = Path(__file__).resolve().parents[2]

PINGFA_TASK = "parse_pingfa_annotation"
KNOWLEDGE_CARD_PATH = (
    Path(__file__).resolve().parent / "knowledge_cards" / "平法-梁.md"
)
RESULT_FILENAME = "rebar_notation.json"
REPORT_FILENAME = "report.json"

# 平法收割的目标图页按文档层视图类型动态派生（梁/板/柱/基础平面图）。
# 传 None 走派生；显式传图号列表可收窄范围（测试与调试用）。
PLAN_VIEW_TYPES_FOR_PINGFA: tuple[str, ...] = (
    "beam_plan",
    "slab_plan",
    "column_plan",
    "pile_plan",
    "pile_cap_plan",
)
BATCH_SIZE = 15
LLM_ATTEMPTS = 2
MAX_TEXT_LENGTH = 40
MAX_CHINESE_CHARS = 4

MARK_RE = re.compile(r"^(WKL|KZL|JZL|JLL|KL|LL|XL|L)(\d+)")
SPAN_RE = re.compile(r"[\(（](\d+)([AB]?)[\)）]")
REBAR_FEATURE_RE = re.compile(r"%%13[0-9]|[\ue530-\ue537\x84]|@\d|^[TB][:：]")
NORMALIZED_REBAR_RE = re.compile(
    r"(?:[ABCDUØ]\d{1,2}@)|(?:\d+[ABCDUØ]\d{1,2})|(?:[GN]\d+[ABCDUØ]\d)|(?:^[TB][:：])"
)
SECTION_ONLY_RE = re.compile(r"^\d{2,4}\s*[xX×]\s*\d{2,4}$")
TOP_ELEVATION_RE = re.compile(r"^梁顶标高")
CHINESE_RE = re.compile(r"[\u4e00-\u9fff]")
NUMBER_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?")
ANNOTATION_PACKAGE_RELATIVE = Path("components") / "annotation_extractor"
ANNOTATION_OBSERVATIONS = "observations.jsonl"

GRADE_NAME_CANON = {
    "HPB300": "A",
    "HRB335": "B",
    "HRB400": "C",
    "HRB500": "D",
}
ALLOWED_GRADES = set(GRADE_NAME_CANON) | {None}
ALLOWED_ROLES = {
    "concentrated",
    "mark_only",
    "in_situ",
    "standalone_rebar",
    "column_row",
    "other",
}
ALLOWED_CANTILEVER = {"none", "one_end", "both_ends", None}
CANTILEVER_SUFFIX = {"one_end": "A", "both_ends": "B"}

DECISION_PROCEDURE = [
    "① 判标注类型：按知识卡第 1 节判定该候选是集中标注组/仅编号引用/"
    "原位标注/孤立配筋文字/柱表行（annotation_role）。",
    "② 切段：每行按分号（; 或 ；）切成段；段是最小解析单元。",
    "③ 逐段归位：按知识卡语法把每一段完整解析到对应结构字段"
    "（编号/跨数/截面/箍筋/上下部纵筋/侧面筋/架立筋/梁顶标高/柱纵筋）。",
    "④ 不认识或不能被语法完整覆盖的段，整段原文照抄进 unparsed_segments，"
    "禁止硬猜、禁止半解析半丢弃、禁止推算原文中不存在的数字。",
]

VALUE_CONTRACT = {
    "annotation_role": "concentrated|mark_only|in_situ|standalone_rebar|column_row|other",
    "mark": "构件编号字符串（如 WKL1）；无编号为 null",
    "member_kind": "编号族前缀（WKL/KL/L/LL/JLL/XL/KZL/JZL）或 column，无法判定为 null",
    "span_count": "跨数整数；未注为 null",
    "cantilever": "none|one_end|both_ends；未注为 null",
    "section_mm": "[b, h] 两个整数（mm）；未注为 null",
    "stirrup": "{grade, dia, spacing_dense, spacing_normal, legs} 或 null；"
    "全长同间距时 spacing_normal=null；grade 取 HPB300/HRB335/HRB400/HRB500，"
    "\\x84 等无法判级的符号 grade=null",
    "top_bars": "上部通长筋 [{count, dia, grade, rank}]；rank 自上而下从 1 起；无为 null",
    "bottom_bars": "下部通长筋，同上；无为 null",
    "side_bars": "{kind: G|N, count, dia, grade} 或 null",
    "erection_bars": "架立筋 [{count, dia, grade}] 或 null",
    "column_longitudinal": "柱表纵筋 [{count, dia, grade, role}]，role 不确定时为 null；"
    "非柱表行为 null",
    "top_elevation_note": "梁顶标高行原文照抄，如 梁顶标高6.000；无为 null",
    "in_situ_overrides": "原位标注 [{side: top|bottom|null, position: support|midspan|null, "
    "bars: [{count, dia, grade, rank}]}]；非原位为 null",
    "unparsed_segments": "无法解析的段的原文列表（整段照抄）",
    "state": "parsed|unresolved",
}


def _grade_symbol(grade: Any) -> str:
    return GRADE_NAME_CANON.get(str(grade) if grade else "", "U")


# ---------------------------------------------------------------------------
# 候选收集（确定性）
# ---------------------------------------------------------------------------


def _derive_target_sheets(documents_path: Path) -> tuple[str, ...]:
    """从文档层派生平法收割目标图页：视图类型为平面图的全部图号。"""

    sheet_number_by_id: dict[str, str] = {}
    plan_sheet_refs: list[str] = []
    for record in read_jsonl(documents_path / "documents.jsonl"):
        object_type = record.get("object_type")
        if object_type == "Sheet":
            sheet_id = str(record.get("sheet_id") or "")
            number = str(record.get("drawing_number") or "")
            if sheet_id and number:
                sheet_number_by_id[sheet_id] = number
        elif object_type == "View":
            if str(record.get("view_type") or "") in PLAN_VIEW_TYPES_FOR_PINGFA:
                plan_sheet_refs.append(str(record.get("sheet_ref") or ""))
    numbers = {
        sheet_number_by_id[ref]
        for ref in plan_sheet_refs
        if ref in sheet_number_by_id
    }
    return tuple(sorted(numbers))


def resolve_annotation_dir(
    documents_dir: str | Path,
    annotation_dir: str | Path | None = None,
) -> Path:
    """标注提取器产物目录。未显式传入时按项目输出约定推断。"""

    if annotation_dir is not None:
        return Path(annotation_dir).expanduser().resolve()
    documents_path = Path(documents_dir).expanduser().resolve()
    return documents_path.parent / ANNOTATION_PACKAGE_RELATIVE


def collect_pingfa_candidates(
    documents_dir: str | Path,
    knowledge_dir: str | Path | None = None,
    *,
    target_sheets: Sequence[str] | None = None,
    annotation_dir: str | Path | None = None,
) -> list[dict[str, Any]]:
    """收集梁平法标注候选：标注提取器行栈 + 柱表结构化行。"""

    documents_path = Path(documents_dir).expanduser().resolve()
    if target_sheets is None:
        target_sheets = _derive_target_sheets(documents_path)
    observations = _load_annotation_groups(
        resolve_annotation_dir(documents_path, annotation_dir)
    )

    candidates: list[dict[str, Any]] = []
    for observation in observations:
        sheet = str(observation.get("drawing_number") or "")
        if target_sheets and sheet not in target_sheets:
            continue
        for group in observation.get("annotations") or []:
            candidate = _candidate_from_annotation_group(group, sheet)
            if candidate is not None:
                candidates.append(candidate)

    structured = load_structured_tables(knowledge_dir)
    if structured:
        candidates.extend(_column_schedule_candidates(structured))

    candidates.sort(key=lambda item: (item["sheet"], item["candidate_id"]))
    return candidates


def _load_annotation_groups(annotation_path: Path) -> list[dict[str, Any]]:
    observations_path = annotation_path / ANNOTATION_OBSERVATIONS
    if not observations_path.is_file():
        raise FileNotFoundError(
            "平法解读需要标注提取器产物 "
            f"{observations_path}；请先跑 --only annotation_extractor。"
        )
    return list(read_jsonl(observations_path))


def _candidate_from_annotation_group(
    group: Mapping[str, Any],
    sheet: str,
) -> dict[str, Any] | None:
    lines: list[dict[str, Any]] = []
    for index, item in enumerate(group.get("lines") or []):
        raw = str(item.get("raw_value") or item.get("value") or "").strip()
        display = str(item.get("value") or raw).strip()
        if not raw:
            continue
        evidence = []
        source_id = item.get("source_record_id")
        if source_id:
            evidence.append(str(source_id))
        if not evidence:
            continue
        bbox = item.get("bbox")
        lines.append(
            {
                "line_id": str(
                    item.get("occurrence_id")
                    or item.get("source_record_id")
                    or index
                ),
                "text": raw,
                "display_text": display,
                "kind": item.get("kind"),
                "bbox": (
                    [float(value) for value in bbox]
                    if isinstance(bbox, Sequence) and len(bbox) == 4
                    else None
                ),
                "evidence_refs": evidence,
            }
        )
    if not lines:
        return None
    if not any(
        _is_beam_annotation_text(line["text"])
        or _is_beam_annotation_text(line["display_text"])
        for line in lines
    ):
        return None
    annotation_id = str(group.get("annotation_id") or "")
    return {
        "candidate_id": "pingfa-candidate:"
        + (annotation_id or digest(sheet + "|" + "+".join(line["line_id"] for line in lines))),
        "annotation_id": annotation_id or None,
        "kind": "plan_annotation_group",
        "sheet": sheet,
        "expected_role": _expected_role(lines),
        "group_role": group.get("role"),
        "lines": lines,
    }


def _is_beam_annotation_text(text: str) -> bool:
    if not text or len(text) > MAX_TEXT_LENGTH:
        return False
    if TOP_ELEVATION_RE.match(text):
        return True
    if len(CHINESE_RE.findall(text)) > MAX_CHINESE_CHARS:
        return False
    if (
        MARK_RE.match(text)
        or REBAR_FEATURE_RE.search(text)
        or SECTION_ONLY_RE.match(text)
    ):
        return True
    canon = canonical_text(text)
    return bool(
        MARK_RE.match(canon)
        or SECTION_ONLY_RE.match(canon)
        or NORMALIZED_REBAR_RE.search(canon)
    )


def _line_looks_like_rebar(line: Mapping[str, Any]) -> bool:
    if line.get("kind") == "rebar_note":
        return True
    text = canonical_text(str(line.get("display_text") or line.get("text") or ""))
    raw = str(line.get("text") or "")
    if MARK_RE.match(text):
        return False
    return bool(REBAR_FEATURE_RE.search(raw) or NORMALIZED_REBAR_RE.search(text))


def _expected_role(group: Sequence[Mapping[str, Any]]) -> str:
    texts = [
        canonical_text(str(line.get("display_text") or line.get("text") or ""))
        for line in group
    ]
    has_mark = any(MARK_RE.match(text) for text in texts)
    rebar_lines = sum(1 for line in group if _line_looks_like_rebar(line))
    if has_mark and rebar_lines >= 1:
        return "concentrated"
    if has_mark:
        return "mark_only"
    if any(re.match(r"^[TB]:", text) for text in texts):
        return "in_situ"
    return "standalone_rebar"


def _column_schedule_candidates(
    structured: Mapping[str, Any],
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for table in structured.get("tables") or []:
        section = (table.get("sections") or {}).get("column_schedule") or {}
        for row in section.get("rows") or []:
            if row.get("state") != "validated":
                continue
            values = row.get("values") or {}
            lines = []
            for field in ("section_text", "longitudinal_text", "stirrup_text"):
                text = values.get(field)
                if text:
                    lines.append(
                        {
                            "line_id": f"{row.get('field')}:{field}",
                            "text": str(text),
                            "bbox": None,
                            "evidence_refs": list(row.get("evidence_refs") or []),
                        }
                    )
            if not lines:
                continue
            candidates.append(
                {
                    "candidate_id": "pingfa-candidate:"
                    + digest(str(table.get("table_id")) + "|" + str(row.get("field"))),
                    "kind": "column_schedule_row",
                    "sheet": str(table.get("drawing_number") or "unknown"),
                    "expected_role": "column_row",
                    "column_mark": values.get("column_mark"),
                    "elevation_range_text": values.get("elevation_range_text"),
                    "lines": lines,
                }
            )
    return candidates


# ---------------------------------------------------------------------------
# LLM 解析
# ---------------------------------------------------------------------------


def _load_knowledge_card() -> str:
    return KNOWLEDGE_CARD_PATH.read_text(encoding="utf-8")


def _build_prompt(
    batch: Sequence[Mapping[str, Any]],
    knowledge_card: str,
) -> str:
    prompt_input = {
        "task": PINGFA_TASK,
        "knowledge_card": knowledge_card,
        "decision_procedure": DECISION_PROCEDURE,
        "instructions": [
            "输入 candidates 是确定性收集好的梁平法标注候选。"
            "kind=plan_annotation_group 的 lines 来自标注提取器已经排好的行栈"
            "（首行通常是编号行）或原位短字，读图层不再重聚；"
            "kind=column_schedule_row 的 lines 依次是柱表行的截面/纵筋/箍筋原文。",
            "对每个 candidate 输出恰好一个 proposal：field=candidate_id，"
            "value_json 为 JSON 编码字符串，内容字段见 value_contract；"
            "evidence_refs 取该候选各行给出的 evidence_refs 并集，不得引用其他值。",
            "严格执行 decision_procedure；所有数字必须来自原文（转义还原后），"
            "解析结果必须能按知识卡语法拼回原文。",
            "无法解析主体内容时 value_json 中 state=unresolved 并把各段放入 "
            "unparsed_segments，proposal.state 用 unresolved；正常解析用 candidate_high。",
        ],
        "value_contract": VALUE_CONTRACT,
        "candidates": [
            {
                "candidate_id": item["candidate_id"],
                "kind": item["kind"],
                "sheet": item["sheet"],
                "lines": [
                    {
                        "line_id": line["line_id"],
                        "text": line["text"],
                        "evidence_refs": list(line["evidence_refs"]),
                    }
                    for line in item["lines"]
                ],
            }
            for item in batch
        ],
        "unknown_policy": "宁可 unresolved / unparsed_segments，也不得编造原文没有的内容。",
    }
    return build_prompt_envelope("平法标注解析", prompt_input)


def _coerce_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return _coerce_int(float(value))
        except ValueError:
            return None
    return None


def _coerce_grade(value: Any) -> str | None:
    text = str(value).strip().upper() if value else None
    return text if text in GRADE_NAME_CANON else None


def _coerce_bars(value: Any) -> list[dict[str, Any]] | None:
    if not isinstance(value, Sequence) or isinstance(value, str):
        return None
    bars: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        count = _coerce_int(item.get("count"))
        dia = _coerce_int(item.get("dia"))
        if count is None or dia is None:
            continue
        bars.append(
            {
                "count": count,
                "dia": dia,
                "grade": _coerce_grade(item.get("grade")),
                "rank": _coerce_int(item.get("rank")) or 1,
            }
        )
    return bars or None


def _coerce_record(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    role = str(value.get("annotation_role") or "").strip() or None
    record: dict[str, Any] = {
        "annotation_role": role if role in ALLOWED_ROLES else "other",
        "mark": (str(value["mark"]).strip().upper() or None)
        if value.get("mark")
        else None,
        "member_kind": (str(value["member_kind"]).strip() or None)
        if value.get("member_kind")
        else None,
        "span_count": _coerce_int(value.get("span_count")),
        "cantilever": value.get("cantilever")
        if value.get("cantilever") in ALLOWED_CANTILEVER
        else None,
        "section_mm": None,
        "stirrup": None,
        "top_bars": _coerce_bars(value.get("top_bars")),
        "bottom_bars": _coerce_bars(value.get("bottom_bars")),
        "side_bars": None,
        "erection_bars": _coerce_bars(value.get("erection_bars")),
        "column_longitudinal": None,
        "top_elevation_note": (str(value["top_elevation_note"]).strip() or None)
        if value.get("top_elevation_note")
        else None,
        "in_situ_overrides": None,
        "unparsed_segments": [
            str(item)
            for item in (value.get("unparsed_segments") or [])
            if str(item).strip()
        ],
        "state": "unresolved"
        if str(value.get("state") or "") == "unresolved"
        else "parsed",
    }

    section = value.get("section_mm")
    if isinstance(section, Sequence) and not isinstance(section, str):
        dims = [_coerce_int(v) for v in section]
        if len(dims) == 2 and all(v is not None for v in dims):
            record["section_mm"] = dims

    stirrup = value.get("stirrup")
    if isinstance(stirrup, Mapping):
        dia = _coerce_int(stirrup.get("dia"))
        dense = _coerce_int(stirrup.get("spacing_dense"))
        if dia is not None and dense is not None:
            normal = _coerce_int(stirrup.get("spacing_normal"))
            record["stirrup"] = {
                "grade": _coerce_grade(stirrup.get("grade")),
                "dia": dia,
                "spacing_dense": dense,
                "spacing_normal": normal,
                "legs": _coerce_int(stirrup.get("legs")),
                "full_dense": normal is None,
            }

    side = value.get("side_bars")
    if isinstance(side, Mapping):
        kind = str(side.get("kind") or "").strip().upper()
        count = _coerce_int(side.get("count"))
        dia = _coerce_int(side.get("dia"))
        if kind in {"G", "N"} and count is not None and dia is not None:
            record["side_bars"] = {
                "kind": kind,
                "count": count,
                "dia": dia,
                "grade": _coerce_grade(side.get("grade")),
            }

    column = value.get("column_longitudinal")
    if isinstance(column, Sequence) and not isinstance(column, str):
        entries = []
        for item in column:
            if not isinstance(item, Mapping):
                continue
            count = _coerce_int(item.get("count"))
            dia = _coerce_int(item.get("dia"))
            if count is None or dia is None:
                continue
            role_text = str(item.get("role") or "").strip() or None
            entries.append(
                {
                    "count": count,
                    "dia": dia,
                    "grade": _coerce_grade(item.get("grade")),
                    "role": role_text
                    if role_text in {"corner", "side_b", "side_h", "all"}
                    else None,
                }
            )
        record["column_longitudinal"] = entries or None

    overrides = value.get("in_situ_overrides")
    if isinstance(overrides, Sequence) and not isinstance(overrides, str):
        entries = []
        for item in overrides:
            if not isinstance(item, Mapping):
                continue
            bars = _coerce_bars(item.get("bars"))
            if not bars:
                continue
            side_text = str(item.get("side") or "").strip() or None
            position = str(item.get("position") or "").strip() or None
            entries.append(
                {
                    "side": side_text if side_text in {"top", "bottom"} else None,
                    "position": position
                    if position in {"support", "midspan"}
                    else None,
                    "bars": bars,
                }
            )
        record["in_situ_overrides"] = entries or None

    return record


# ---------------------------------------------------------------------------
# 三道防伪（确定性代码）
# ---------------------------------------------------------------------------


def _record_numbers(record: Mapping[str, Any]) -> list[float]:
    numbers: list[float] = []

    def _push(value: Any) -> None:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            numbers.append(float(value))

    _push(record.get("span_count"))
    for dim in record.get("section_mm") or []:
        _push(dim)
    stirrup = record.get("stirrup")
    if stirrup:
        for key in ("dia", "spacing_dense", "spacing_normal", "legs"):
            _push(stirrup.get(key))
    for key in ("top_bars", "bottom_bars", "erection_bars", "column_longitudinal"):
        for bar in record.get(key) or []:
            _push(bar.get("count"))
            _push(bar.get("dia"))
    side = record.get("side_bars")
    if side:
        _push(side.get("count"))
        _push(side.get("dia"))
    for entry in record.get("in_situ_overrides") or []:
        for bar in entry.get("bars") or []:
            _push(bar.get("count"))
            _push(bar.get("dia"))
    return numbers


def digit_check(
    lines: Sequence[str],
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """防伪①：解析结果的所有数字必须在原文（转义还原后）逐字出现。"""

    full_text = ";".join(
        canonical_text(text, keep_spaces=True) for text in lines
    )
    tokens = {
        float(token) for token in NUMBER_TOKEN_RE.findall(full_text)
    }
    failures: list[str] = []
    for number in _record_numbers(record):
        if not any(abs(number - token) <= 1e-9 for token in tokens):
            failures.append(_format_number(number))
    mark = record.get("mark")
    if mark and canonical_text(str(mark)) not in full_text:
        failures.append(f"mark:{mark}")
    return {
        "status": "pass" if not failures else "fail",
        "failures": failures,
    }


def _format_number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def _bars_line_string(bars: Sequence[Mapping[str, Any]] | None) -> str | None:
    """把一侧纵筋组拼回平法写法（总数+符号+直径[+分排]，混径用 +）。"""

    if not bars:
        return None
    ranks = sorted({int(bar["rank"]) for bar in bars})
    signatures = {(bar["grade"], bar["dia"]) for bar in bars}
    if len(signatures) == 1 and len(ranks) > 1:
        if ranks != list(range(1, len(ranks) + 1)):
            return None
        per_rank: list[int] = []
        for rank in ranks:
            entries = [bar for bar in bars if int(bar["rank"]) == rank]
            if len(entries) != 1:
                return None
            per_rank.append(int(entries[0]["count"]))
        grade, dia = next(iter(signatures))
        total = sum(per_rank)
        return (
            f"{total}{_grade_symbol(grade)}{dia}"
            + "/".join(str(count) for count in per_rank)
        )
    if len(ranks) == 1:
        return "+".join(
            f"{int(bar['count'])}{_grade_symbol(bar['grade'])}{int(bar['dia'])}"
            for bar in bars
        )
    return None


def _rebuild_pool(record: Mapping[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
    """从解析结果按平法语法重建段池；不可重建的字段组合返回错误。"""

    pool: list[dict[str, Any]] = []

    def _add(kind: str, text: str | None) -> bool:
        if text is None:
            return False
        pool.append({"kind": kind, "text": text, "used": False})
        return True

    mark = record.get("mark")
    if mark:
        line = canonical_text(str(mark))
        span = record.get("span_count")
        if span is not None:
            suffix = CANTILEVER_SUFFIX.get(str(record.get("cantilever")), "")
            line += f"({int(span)}{suffix})"
        section = record.get("section_mm")
        if section:
            line += f"{int(section[0])}x{int(section[1])}"
    elif record.get("section_mm"):
        section = record["section_mm"]
        line = f"{int(section[0])}x{int(section[1])}"
    else:
        line = None
    if line is not None:
        _add("mark_line", line)

    stirrup = record.get("stirrup")
    if stirrup:
        text = (
            f"{_grade_symbol(stirrup.get('grade'))}{int(stirrup['dia'])}"
            f"@{int(stirrup['spacing_dense'])}"
        )
        if stirrup.get("spacing_normal") is not None:
            text += f"/{int(stirrup['spacing_normal'])}"
        if stirrup.get("legs") is not None:
            text += f"({int(stirrup['legs'])})"
        _add("stirrup", text)

    top = _bars_line_string(record.get("top_bars"))
    erection = record.get("erection_bars")
    if top is not None and erection:
        top += "".join(
            f"+({int(bar['count'])}{_grade_symbol(bar['grade'])}{int(bar['dia'])})"
            for bar in erection
        )
    elif erection and top is None:
        return [], "erection_bars_without_top_bars"
    if record.get("top_bars") and top is None:
        return [], "top_bars_not_reconstructible"
    if top is not None:
        _add("top", top)

    bottom = _bars_line_string(record.get("bottom_bars"))
    if record.get("bottom_bars") and bottom is None:
        return [], "bottom_bars_not_reconstructible"
    if bottom is not None:
        _add("bottom", bottom)

    side = record.get("side_bars")
    if side:
        _add(
            "side",
            f"{side['kind']}{int(side['count'])}"
            f"{_grade_symbol(side.get('grade'))}{int(side['dia'])}",
        )

    for entry in record.get("column_longitudinal") or []:
        _add(
            "column",
            f"{int(entry['count'])}{_grade_symbol(entry.get('grade'))}"
            f"{int(entry['dia'])}",
        )

    if record.get("top_elevation_note"):
        _add("top_elevation", canonical_text(str(record["top_elevation_note"])))

    for entry in record.get("in_situ_overrides") or []:
        text = _bars_line_string(entry.get("bars"))
        if text is None:
            return [], "in_situ_bars_not_reconstructible"
        pool.append(
            {
                "kind": "in_situ",
                "side": entry.get("side"),
                "text": text,
                "used": False,
            }
        )

    for segment in record.get("unparsed_segments") or []:
        _add("unparsed", canonical_text(str(segment)))

    return pool, None


def reconstruction_check(
    lines: Sequence[str],
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """防伪②：反向重组校验——解析结果拼回的段集必须与原文段集完全一致。

    比对在归一化坐标系（canonical_text）进行；上/下部通长筋行（`上;下` 或
    `T:…;B:…`）额外做顺序校验，防止上下互换后仍通过多重集比对。
    """

    original_lines = [
        [seg for seg in canonical_text(text).split(";") if seg]
        for text in lines
    ]
    pool, build_error = _rebuild_pool(record)
    if build_error:
        return {
            "status": "fail",
            "reason": build_error,
            "missing_in_reconstruction": [],
            "extra_in_reconstruction": [],
            "order_violations": [],
        }

    def _take(predicate: Any) -> dict[str, Any] | None:
        for item in pool:
            if not item["used"] and predicate(item):
                item["used"] = True
                return item
        return None

    top_item = next((i for i in pool if i["kind"] == "top"), None)
    bottom_item = next((i for i in pool if i["kind"] == "bottom"), None)
    missing: list[str] = []
    order_violations: list[str] = []

    for segments in original_lines:
        # 无前缀双段纵筋行：必须按「上;下」顺序对应 top/bottom。
        if (
            len(segments) == 2
            and top_item is not None
            and bottom_item is not None
            and not top_item["used"]
            and not bottom_item["used"]
            and not segments[0].startswith(("T:", "B:"))
            and {segments[0], segments[1]}
            == {top_item["text"], bottom_item["text"]}
        ):
            if segments[0] != top_item["text"]:
                order_violations.append(
                    f"top/bottom swapped: {segments[0]};{segments[1]}"
                )
            top_item["used"] = True
            bottom_item["used"] = True
            continue
        for segment in segments:
            if segment.startswith("T:") or segment.startswith("B:"):
                side = "top" if segment.startswith("T:") else "bottom"
                content = segment[2:]
                matched = _take(
                    lambda item, side=side, content=content: (
                        (item["kind"] == side and item["text"] == content)
                        or (
                            item["kind"] == "in_situ"
                            and item.get("side") == side
                            and item["text"] == content
                        )
                        or (item["kind"] == "unparsed" and item["text"] == segment)
                    )
                )
            else:
                matched = _take(
                    lambda item, segment=segment: item["text"] == segment
                )
            if matched is None:
                missing.append(segment)

    extra = [item["text"] for item in pool if not item["used"]]

    # 柱纵筋分组的组间顺序校验。
    column_items = [item["text"] for item in pool if item["kind"] == "column"]
    if column_items:
        joined = ";".join(column_items)
        if not any(
            joined == ";".join(segments) for segments in original_lines
        ):
            order_violations.append(f"column_longitudinal order: {joined}")

    passed = not missing and not extra and not order_violations
    return {
        "status": "pass" if passed else "fail",
        "missing_in_reconstruction": missing,
        "extra_in_reconstruction": extra,
        "order_violations": order_violations,
    }


def cross_table_check(
    results: Sequence[Mapping[str, Any]],
    structured: Mapping[str, Any] | None,
) -> None:
    """防伪③：同名构件截面/跨数跨记录、跨表比对；不一致标 conflict，两值都保留。"""

    declared: dict[str, list[dict[str, Any]]] = {}
    for result in results:
        record = result.get("parse")
        if not record or not record.get("mark"):
            continue
        if result.get("checks", {}).get("reconstruction", {}).get("status") != "pass":
            continue
        declared.setdefault(str(record["mark"]), []).append(
            {
                "source": result["candidate_id"],
                "sheet": result.get("sheet"),
                "section_mm": record.get("section_mm"),
                "span_count": record.get("span_count"),
            }
        )

    for table in (structured or {}).get("tables") or []:
        for kind, section in (table.get("sections") or {}).items():
            for row in section.get("rows") or []:
                values = row.get("values") or {}
                mark = next(
                    (
                        str(values[key]).strip().upper()
                        for key in values
                        if key.endswith("_mark") and values.get(key)
                    ),
                    None,
                )
                if not mark or not MARK_RE.match(mark):
                    continue
                section_text = values.get("section_text")
                section_mm = None
                if section_text:
                    match = re.match(
                        r"^(\d{2,4})x(\d{2,4})$", canonical_text(str(section_text))
                    )
                    if match:
                        section_mm = [int(match.group(1)), int(match.group(2))]
                declared.setdefault(mark, []).append(
                    {
                        "source": f"schedule:{table.get('table_id')}:{row.get('field')}",
                        "sheet": table.get("drawing_number"),
                        "section_mm": section_mm,
                        "span_count": None,
                    }
                )

    verdicts: dict[str, dict[str, Any]] = {}
    for mark, entries in declared.items():
        sections = {
            tuple(entry["section_mm"])
            for entry in entries
            if entry.get("section_mm")
        }
        spans = {
            entry["span_count"]
            for entry in entries
            if entry.get("span_count") is not None
        }
        conflicts: list[str] = []
        if len(sections) > 1:
            conflicts.append("section_mm")
        if len(spans) > 1:
            conflicts.append("span_count")
        comparable = len(entries) > 1
        verdicts[mark] = {
            "status": "conflict"
            if conflicts
            else ("consistent" if comparable else "no_counterpart"),
            "conflict_fields": conflicts,
            "declarations": entries,
        }

    for result in results:
        record = result.get("parse")
        mark = str(record["mark"]) if record and record.get("mark") else None
        if mark and mark in verdicts:
            verdict = verdicts[mark]
            result["checks"]["cross_table"] = {
                "status": verdict["status"],
                "mark": mark,
                "conflict_fields": list(verdict["conflict_fields"]),
                "declarations": [dict(e) for e in verdict["declarations"]],
            }
        else:
            result["checks"]["cross_table"] = {
                "status": "not_applicable",
                "mark": mark,
            }


# ---------------------------------------------------------------------------
# 采样合并与状态判定
# ---------------------------------------------------------------------------


def _deterministic_mark_only(item: Mapping[str, Any]) -> dict[str, Any] | None:
    """Recover ``JLL3(2)`` / ``JLL3（2）`` when LLM samples disagree or fail."""

    if str(item.get("expected_role") or "") != "mark_only":
        return None
    texts = [str(line.get("text") or "") for line in item.get("lines") or []]
    if len(texts) != 1:
        return None
    parsed = parse_mark_span_text(texts[0], require_only=True)
    if parsed is None:
        return None
    return {
        "annotation_role": "mark_only",
        "mark": parsed["mark"],
        "member_kind": parsed["member_kind"],
        "span_count": parsed["span_count"],
        "cantilever": parsed["cantilever"],
        "section_mm": None,
        "stirrup": None,
        "top_bars": None,
        "bottom_bars": None,
        "side_bars": None,
        "erection_bars": None,
        "column_longitudinal": None,
        "top_elevation_note": None,
        "in_situ_overrides": None,
        "unparsed_segments": [],
        "state": "parsed",
    }


def _content_key(record: Mapping[str, Any]) -> str:
    """一致性比较键：只比解析内容，annotation_role 分类标签的措辞差异不算分歧。"""

    content = {
        key: value
        for key, value in record.items()
        if key != "annotation_role"
    }
    return json.dumps(content, ensure_ascii=False, sort_keys=True)


def _merge_attempts(
    attempts: Sequence[Mapping[str, Any]],
    *,
    expected_role: str | None = None,
) -> dict[str, Any]:
    """两次采样一致性合并：通过防伪校验的采样值一致才算数（参照 levels.py）。"""

    parsed = [item for item in attempts if item.get("record") is not None]
    if not parsed:
        return {
            "record": None,
            "checks": None,
            "agreement": f"0/{len(attempts)}",
            "merge_reason": "no_llm_parse",
        }
    valid = [item for item in parsed if item["checks_pass"]]
    if valid:
        keys = {_content_key(item["record"]) for item in valid}
        if len(keys) == 1:
            if len(valid) < 2:
                return {
                    "record": None,
                    "checks": None,
                    "agreement": f"{len(valid)}/{len(attempts)}",
                    "merge_reason": "single_validated_sample",
                }
            chosen = next(
                (
                    item
                    for item in valid
                    if item["record"].get("annotation_role") == expected_role
                ),
                valid[0],
            )
            return {
                "record": chosen["record"],
                "checks": chosen["checks"],
                "agreement": f"{len(valid)}/{len(attempts)}",
                "merge_reason": "validated_attempts_agree",
            }
        return {
            "record": None,
            "checks": None,
            "agreement": f"{len(valid)}/{len(attempts)}",
            "merge_reason": "validated_attempts_disagree",
            "variants": [item["record"] for item in valid],
        }
    chosen = parsed[0]
    return {
        "record": chosen["record"],
        "checks": chosen["checks"],
        "agreement": f"0/{len(attempts)}",
        "merge_reason": "no_attempt_passed_checks",
    }


def _final_state(result: Mapping[str, Any]) -> str:
    merge_reason = result.get("merge_reason")
    if merge_reason == "no_llm_parse":
        return "unresolved"
    if merge_reason == "deterministic_mark_span":
        return "resolved"
    if merge_reason in {"validated_attempts_disagree", "single_validated_sample"}:
        return "sampling_disagreement"
    checks = result.get("checks") or {}
    if (checks.get("reconstruction") or {}).get("status") != "pass":
        return "reconstruction_mismatch"
    if (checks.get("digit") or {}).get("status") != "pass":
        return "digit_check_failed"
    record = result.get("parse") or {}
    if result.get("expected_role") == "concentrated":
        if (
            not record.get("mark")
            or record.get("span_count") is None
            or not record.get("section_mm")
        ):
            return "unresolved"
    if record.get("state") == "unresolved":
        return "unresolved"
    if record.get("unparsed_segments"):
        return "resolved_with_unparsed"
    return "resolved"


# ---------------------------------------------------------------------------
# 编排
# ---------------------------------------------------------------------------


def parse_pingfa_annotations(
    *,
    documents_dir: str | Path,
    knowledge_dir: str | Path | None,
    output_dir: str | Path,
    use_llm: bool = True,
    attempts: int = LLM_ATTEMPTS,
    workspace: str | Path = PROJECT_ROOT,
    annotation_dir: str | Path | None = None,
) -> dict[str, Any]:
    """跑通平法标注解读全链路：候选收集→LLM→三道防伪→合并→落盘。

    产物：``output_dir/rebar_notation.json``（逐条明细）与
    ``output_dir/report.json``（汇总指标）。pipeline 接线时把
    documents_dir 指向 documents/、knowledge_dir 指向 knowledge/、
    annotation_dir 指向 components/annotation_extractor 即可。
    """

    output_path = Path(output_dir).expanduser().resolve()
    knowledge_card = _load_knowledge_card()
    candidates = collect_pingfa_candidates(
        documents_dir,
        knowledge_dir,
        annotation_dir=annotation_dir,
    )
    structured = load_structured_tables(knowledge_dir)

    results: list[dict[str, Any]] = []
    llm_meta = standard_llm_meta(
        PINGFA_TASK,
        status="not_requested" if not use_llm else "completed",
    )

    attempt_records: dict[str, list[dict[str, Any]]] = {
        item["candidate_id"]: [] for item in candidates
    }

    if use_llm and candidates and attempts > 0:
        runner = LLMTaskRunner(
            LLMProvider(workspace=workspace),
            task=PINGFA_TASK,
            sampling_attempts=attempts,
        )
        task_batches = make_batches(
            candidates,
            batch_size=BATCH_SIZE,
            prompt_builder=lambda batch, index: _build_prompt(
                batch, knowledge_card
            ),
        )
        for outcome in runner.run(task_batches, order="batch_major"):
            llm_meta["call_count"] += 1
            if not outcome.ok:
                llm_meta["errors"].append(outcome.error)
                continue
            llm_meta["model"] = outcome.model
            llm_meta["reasoning_effort"] = outcome.reasoning_effort
            proposals = outcome.proposals_by_field()
            batch = outcome.batch.items
            line_texts = {
                item["candidate_id"]: [line["text"] for line in item["lines"]]
                for item in batch
            }
            allowed_refs = {
                item["candidate_id"]: {
                    ref
                    for line in item["lines"]
                    for ref in line["evidence_refs"]
                }
                for item in batch
            }
            for item in batch:
                candidate_id = item["candidate_id"]
                proposal = proposals.get(candidate_id)
                record = (
                    _coerce_record(proposal.get("value"))
                    if proposal
                    else None
                )
                if record is None:
                    attempt_records[candidate_id].append(
                        {"record": None, "checks": None, "checks_pass": False}
                    )
                    continue
                cited = {
                    str(ref) for ref in proposal.get("evidence_refs") or []
                }
                refs_ok = bool(cited) and cited <= allowed_refs[candidate_id]
                digit = digit_check(line_texts[candidate_id], record)
                reconstruction = reconstruction_check(
                    line_texts[candidate_id], record
                )
                checks = {
                    "evidence_refs": {
                        "status": "pass" if refs_ok else "fail",
                    },
                    "digit": digit,
                    "reconstruction": reconstruction,
                }
                attempt_records[candidate_id].append(
                    {
                        "record": record,
                        "checks": checks,
                        "checks_pass": refs_ok
                        and digit["status"] == "pass"
                        and reconstruction["status"] == "pass",
                    }
                )

    for item in candidates:
        merged = _merge_attempts(
            attempt_records[item["candidate_id"]],
            expected_role=item["expected_role"],
        )
        if merged.get("record") is None:
            recovered = _deterministic_mark_only(item)
            if recovered is not None:
                merged = {
                    "record": recovered,
                    "checks": {
                        "evidence_refs": {"status": "pass"},
                        "digit": {"status": "pass", "failures": []},
                        "reconstruction": {
                            "status": "pass",
                            "missing_in_reconstruction": [],
                            "extra_in_reconstruction": [],
                            "order_violations": [],
                        },
                    },
                    "agreement": merged.get("agreement") or "0/0",
                    "merge_reason": "deterministic_mark_span",
                }
        result = {
            "candidate_id": item["candidate_id"],
            "annotation_id": item.get("annotation_id"),
            "kind": item["kind"],
            "sheet": item["sheet"],
            "expected_role": item["expected_role"],
            "group_role": item.get("group_role"),
            "lines": [dict(line) for line in item["lines"]],
            "source_text": " | ".join(line["text"] for line in item["lines"]),
            "evidence_refs": sorted(
                {ref for line in item["lines"] for ref in line["evidence_refs"]}
            ),
            "parse": merged["record"],
            "agreement": merged["agreement"],
            "merge_reason": merged["merge_reason"],
            "checks": merged["checks"]
            or {
                "evidence_refs": {"status": "not_run"},
                "digit": {"status": "not_run"},
                "reconstruction": {"status": "not_run"},
            },
        }
        if "variants" in merged:
            result["variants"] = merged["variants"]
        results.append(result)

    cross_table_check(results, structured)
    for result in results:
        result["state"] = (
            _final_state(result) if use_llm else "not_requested"
        )

    summary = _summarize(results, llm_meta)
    record_payload = {
        "schema_version": "0.1.0",
        "object_type": "PingfaAnnotationResolution",
        "task": PINGFA_TASK,
        "status": llm_meta["status"],
        "knowledge_card": str(KNOWLEDGE_CARD_PATH),
        "documents_dir": str(Path(documents_dir).expanduser().resolve()),
        "annotation_dir": str(
            resolve_annotation_dir(documents_dir, annotation_dir)
        ),
        "llm": llm_meta,
        "summary": summary,
        "results": results,
    }
    write_json(output_path / RESULT_FILENAME, record_payload)

    report = {
        "schema_version": "0.1.0",
        "object_type": "PingfaAnnotationReport",
        "task": PINGFA_TASK,
        "summary": summary,
        "unparsed_segments": _unparsed_inventory(results),
        "conflicts": [
            {
                "candidate_id": result["candidate_id"],
                "mark": result["checks"]["cross_table"].get("mark"),
                "conflict_fields": result["checks"]["cross_table"].get(
                    "conflict_fields"
                ),
                "declarations": result["checks"]["cross_table"].get(
                    "declarations"
                ),
            }
            for result in results
            if result["checks"].get("cross_table", {}).get("status") == "conflict"
        ],
        "sampling_disagreements": [
            {
                "candidate_id": result["candidate_id"],
                "source_text": result["source_text"],
                "variants": result.get("variants"),
            }
            for result in results
            if result["state"] == "sampling_disagreement"
        ],
        "failed_records": [
            {
                "candidate_id": result["candidate_id"],
                "sheet": result["sheet"],
                "state": result["state"],
                "source_text": result["source_text"],
                "checks": result["checks"],
            }
            for result in results
            if result["state"]
            in {"unresolved", "reconstruction_mismatch", "digit_check_failed"}
        ],
    }
    write_json(output_path / REPORT_FILENAME, report)
    return record_payload


def _unparsed_inventory(
    results: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    inventory: list[dict[str, Any]] = []
    for result in results:
        record = result.get("parse") or {}
        for segment in record.get("unparsed_segments") or []:
            inventory.append(
                {
                    "candidate_id": result["candidate_id"],
                    "sheet": result["sheet"],
                    "segment": segment,
                    "source_text": result["source_text"],
                }
            )
    return inventory


def _summarize(
    results: Sequence[Mapping[str, Any]],
    llm_meta: Mapping[str, Any],
) -> dict[str, Any]:
    def _rate(numerator: int, denominator: int) -> float | None:
        return round(numerator / denominator, 4) if denominator else None

    states: dict[str, int] = {}
    roles: dict[str, int] = {}
    for result in results:
        states[result.get("state", "unknown")] = (
            states.get(result.get("state", "unknown"), 0) + 1
        )
        roles[result["expected_role"]] = roles.get(result["expected_role"], 0) + 1

    concentrated = [
        r for r in results if r["expected_role"] == "concentrated"
    ]
    main_chain_ok = [
        r
        for r in concentrated
        if r.get("parse")
        and r["parse"].get("mark")
        and r["parse"].get("span_count") is not None
        and r["parse"].get("section_mm")
        and r["state"] in {"resolved", "resolved_with_unparsed"}
    ]
    with_parse = [r for r in results if r.get("parse") is not None]
    reconstruction_pass = [
        r
        for r in with_parse
        if r["checks"].get("reconstruction", {}).get("status") == "pass"
    ]
    digit_pass = [
        r
        for r in with_parse
        if r["checks"].get("digit", {}).get("status") == "pass"
    ]
    cross_states = [
        r["checks"].get("cross_table", {}).get("status") for r in results
    ]
    cross_compared = [
        s for s in cross_states if s in {"consistent", "conflict"}
    ]

    return {
        "candidate_count": len(results),
        "expected_role_counts": roles,
        "state_counts": states,
        "llm_call_count": llm_meta.get("call_count", 0),
        "main_chain": {
            "denominator_concentrated": len(concentrated),
            "resolved": len(main_chain_ok),
            "rate": _rate(len(main_chain_ok), len(concentrated)),
        },
        "reconstruction": {
            "checked": len(with_parse),
            "passed": len(reconstruction_pass),
            "rate": _rate(len(reconstruction_pass), len(with_parse)),
        },
        "digit_check": {
            "checked": len(with_parse),
            "passed": len(digit_pass),
            "rate": _rate(len(digit_pass), len(with_parse)),
        },
        "cross_table": {
            "compared": len(cross_compared),
            "consistent": cross_compared.count("consistent"),
            "conflict": cross_compared.count("conflict"),
            "rate": _rate(
                cross_compared.count("consistent"), len(cross_compared)
            ),
        },
        "unparsed_segment_count": sum(
            len((r.get("parse") or {}).get("unparsed_segments") or [])
            for r in results
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="平法标注解读 parse_pingfa_annotation")
    parser.add_argument("--documents-dir", required=True)
    parser.add_argument("--knowledge-dir", default=None)
    parser.add_argument("--annotation-dir", default=None)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--no-llm", action="store_true")
    parser.add_argument("--attempts", type=int, default=LLM_ATTEMPTS)
    args = parser.parse_args()
    payload = parse_pingfa_annotations(
        documents_dir=args.documents_dir,
        knowledge_dir=args.knowledge_dir,
        output_dir=args.output_dir,
        use_llm=not args.no_llm,
        attempts=args.attempts,
        annotation_dir=args.annotation_dir,
    )
    print(
        json.dumps(
            {"status": payload["status"], "summary": payload["summary"]},
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
