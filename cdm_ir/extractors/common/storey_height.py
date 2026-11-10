"""多源收割层高，并确定性推导楼层结构标高。

实现住 ``cdm_ir.extractors.common``；``observations.storey_heights`` 再导出。

结构施工图里层高几乎总是写在这几处，按可靠度从高到低：

1. 16G101「结构层楼面标高、结构层高」表（柱/梁/板图上的标准块）。
   这是结构楼面标高的权威源。总说明 1.2 给的是建筑层高，常与表差
   50–100mm（板厚/室内外）。图纸目录只有图名，没有层高数字。
2. 总说明 1.2 条款（「地上三层，每层均为 4.500m」/「一层为 4.500m」）
3. 柱配筋图图名竖向分段（「基础顶~4.450 / 4.450~8.950」）
4. 梁/板图名给出的楼层名（二层、三层、屋面、飘架层）——只有名字

本模块只做确定性收割与算术推导：数值必须能在原文逐字找到，或等于
「柱图分段顶 − 说明层高」这类声明过的算式。层高表有数时，说明/柱图
只作校核，冲突记入 conflicts，不以说明覆盖表。不硬造基础顶。
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.spatial import Level

STOREY_NUMBER_CHARS = "一二三四五六七八九十百零〇两"

ABOVE_GROUND_RE = re.compile(
    rf"地上\s*([{STOREY_NUMBER_CHARS}\d]+)\s*层(?!\s*层高)"
)
UNIFORM_HEIGHT_RE = re.compile(
    r"每层均?为\s*([-+−]?\d+(?:\.\d+)?)\s*(?:m|米)",
    re.IGNORECASE,
)
NAMED_HEIGHT_RE = re.compile(
    rf"((?:地下|地上)?[{STOREY_NUMBER_CHARS}\d]+层)"
    r"(?:层高)?\s*为\s*([-+−]?\d+(?:\.\d+)?)\s*(?:m|米)",
    re.IGNORECASE,
)
BUILDING_HEIGHT_RE = re.compile(
    r"房屋(?:结构)?高度为\s*([-+−]?\d+(?:\.\d+)?)\s*(?:m|米)",
    re.IGNORECASE,
)
INDOOR_OUTDOOR_RE = re.compile(
    r"室内外高差为\s*([-+−]?\d+(?:\.\d+)?)\s*(?:m|米)"
    r"|室内为高差为\s*([-+−]?\d+(?:\.\d+)?)\s*(?:m|米)",
    re.IGNORECASE,
)
LADDER_SEGMENT_RE = re.compile(
    r"^(?P<low>基础顶|[-−]?\d+\.\d{2,3})(?:标高)?\s*[~～\-−–—]\s*"
    r"(?P<high>[-−]?\d+\.\d{2,3})(?:标高)?.*柱.*图$"
)
STOREY_NAME_RE = re.compile(
    rf"(飘架层|地下[{STOREY_NUMBER_CHARS}\d]+层|"
    rf"地上[{STOREY_NUMBER_CHARS}\d]+层|"
    rf"[{STOREY_NUMBER_CHARS}\d]+层|屋面)"
)
ARCHITECTURAL_PLAN_DATUM_RE = re.compile(
    r"^(?:%%P|±)\s*(?P<value>0(?:\.0{2,3})?)$",
    re.IGNORECASE,
)
COMBINED_STOREY_PLAN_RE = re.compile(
    rf"[{STOREY_NUMBER_CHARS}\d]+(?:层)?\s*(?:[~～–—至、,，/]|\band\b)\s*"
    rf"[{STOREY_NUMBER_CHARS}\d]+层",
    re.IGNORECASE,
)
STRUCTURAL_PLAN_TITLE_TOKENS = (
    "结构",
    "配筋",
    "梁平法",
    "板平法",
    "柱平法",
    "基础平面",
    "承台平面",
    "桩位平面",
)
SHEET_HEIGHT_RANGE_RE = re.compile(
    r"(?:^|[^\w.])h\s*=\s*([-+−]?\d+\.\d{2,3})\s*[~～\-−–—]\s*([-+−]?\d+\.\d{2,3})",
    re.IGNORECASE,
)
SHEET_HEIGHT_SINGLE_RE = re.compile(
    r"(?:^|[^\w.])h\s*=\s*([-+−]?\d+\.\d{2,3})\s*$",
    re.IGNORECASE,
)
STOREY_TABLE_TITLE = "结构层楼面标高"
EMBEDMENT_RE = re.compile(r"上部结构嵌固部位[：:]\s*(\S+)")
TABLE_NUMBER_RE = re.compile(r"^[-+−]?\d+(?:\.\d+)?$")
NON_HEIGHT_TOKENS = {"实际高度", "按实际", "嵌固端"}


def collect_storey_height_schedule(
    documents_dir: str | Path,
) -> dict[str, Any]:
    """从说明、柱图图名、梁板图名收割并拼接层高表。"""

    path = Path(documents_dir).expanduser().resolve()
    notes = _harvest_notes(path)
    ladder = _harvest_column_ladder(path)
    names = _harvest_storey_names(path)
    table = _harvest_storey_table(path)
    sheet_ranges = _harvest_sheet_height_ranges(path)
    architectural_plan_datums = _harvest_architectural_plan_datums(path)
    rows, derived, conflicts = _synthesize(
        notes,
        ladder,
        names,
        table,
        sheet_ranges,
        architectural_plan_datums,
    )
    resolved_names = {item["level_name"] for item in derived}
    return {
        "schema_version": "0.1.0",
        "object_type": "StoreyHeightSchedule",
        "status": "resolved" if rows or derived else "empty",
        "notes": notes,
        "column_ladder": ladder,
        "storey_table": table,
        "sheet_ranges": sheet_ranges,
        "architectural_plan_datums": architectural_plan_datums,
        "named_storeys": names,
        "unresolved_named_storeys": [
            name for name in names if name not in resolved_names
        ],
        "rows": rows,
        "derived_elevations": derived,
        "conflicts": conflicts,
    }


def ensure_schedule_levels(
    spatial_objects: list[dict[str, Any]],
    schedule: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """层高表或柱图分段引用了某 Level 而集合中缺失时补记录（不带标高）。"""

    needed: list[tuple[str, str]] = []
    if (schedule.get("column_ladder") or {}).get("starts_at_foundation_top"):
        needed.append(("基础顶", "structural_datum"))
    for item in schedule.get("derived_elevations") or []:
        name = str(item.get("level_name") or "")
        kind = str(item.get("level_kind") or "semantic_storey_level")
        if name:
            needed.append((name, kind))
    existing = {
        _normalise(str(record.get("name") or ""))
        for record in spatial_objects
        if record.get("object_type") == "Level"
    }
    for record in spatial_objects:
        if record.get("object_type") != "Level":
            continue
        for alias in record.get("aliases") or ():
            existing.add(_normalise(str(alias)))

    building_id = next(
        (
            str(record.get("spatial_object_id"))
            for record in spatial_objects
            if record.get("object_type") == "Building"
        ),
        None,
    ) or next(
        (
            str(record.get("building_ref"))
            for record in spatial_objects
            if record.get("building_ref")
        ),
        None,
    )
    if not building_id:
        return []

    created: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name, kind in needed:
        key = _normalise(name)
        if not key or key in existing or key in seen:
            continue
        seen.add(key)
        evidence_refs = _evidence_for_name(schedule, name)
        building_key = str(building_id).removeprefix("building:")
        level_id = f"level:{building_key}:{_digest(kind + '|' + name)}"
        record = Level(
            level_id=level_id,
            building_ref=str(building_id),
            name=name,
            level_kind=kind,
            aliases=(name,),
            elevation_value=None,
            elevation_unit=None,
            datum_kind="semantic_level_without_numeric_elevation",
            evidence_refs=tuple(evidence_refs),
        ).to_record()
        record["level_origin"] = {
            "kind": "storey_height_schedule",
            "level_name": name,
        }
        spatial_objects.append(record)
        created.append(record)
        existing.add(key)
    return created


def schedule_resolutions(
    levels: Sequence[Mapping[str, Any]],
    schedule: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """把层高表推导值落到已有 Level 上（确定性，不经 LLM）。"""

    derived = list(schedule.get("derived_elevations") or [])
    if not derived:
        return {}
    grouped_by_name: dict[str, list[Mapping[str, Any]]] = {}
    for item in derived:
        name = _normalise(str(item.get("level_name") or ""))
        if name:
            grouped_by_name.setdefault(name, []).append(item)
    by_name: dict[str, dict[str, Any]] = {}
    for name, items in grouped_by_name.items():
        values = {
            round(float(item["elevation_m"]), 6)
            for item in items
            if _to_float(item.get("elevation_m")) is not None
        }
        if len(values) != 1:
            # 建筑完成面与结构楼面可合理地相差 50–150 mm。
            # 通用 Level 无专业语义时不选边，冲突留在 schedule 中。
            continue
        merged = dict(items[0])
        merged["elevation_m"] = values.pop()
        merged["evidence_refs"] = _merge_refs(
            item.get("evidence_refs") or [] for item in items
        )
        merged["elevation_components"] = [
            {
                "elevation_m": float(item["elevation_m"]),
                "elevation_semantics": (
                    str(item.get("elevation_semantics") or "") or None
                ),
                "origin": str(item.get("origin") or "") or None,
                "evidence_refs": list(item.get("evidence_refs") or []),
                "formula": str(item.get("formula") or "") or None,
                "reason": str(item.get("reason") or "") or None,
            }
            for item in items
            if _to_float(item.get("elevation_m")) is not None
        ]
        origins = list(dict.fromkeys(str(item.get("origin") or "") for item in items))
        semantics = list(
            dict.fromkeys(
                str(item.get("elevation_semantics") or "")
                for item in items
                if item.get("elevation_semantics")
            )
        )
        if len(origins) > 1:
            merged["origin"] = "corroborated_storey_height_schedule"
        if len(semantics) == 1:
            merged["elevation_semantics"] = semantics[0]
        elif len(semantics) > 1:
            merged["elevation_semantics"] = "corroborated_cross_semantics"
        by_name[name] = merged

    resolved: dict[str, dict[str, Any]] = {}
    for level in levels:
        level_id = str(level.get("spatial_object_id") or level.get("level_id") or "")
        if not level_id:
            continue
        names = [_normalise(str(level.get("name") or ""))]
        names.extend(_normalise(str(alias)) for alias in (level.get("aliases") or ()))
        match = next((by_name[name] for name in names if name in by_name), None)
        if match is None:
            match = _fuzzy_storey_match(names, by_name)
        if match is None:
            continue
        resolved[level_id] = {
            "status": "resolved",
            "level_name": str(level.get("name") or match.get("level_name")),
            "elevation_m": float(match["elevation_m"]),
            "origin": "storey_height_schedule",
            "schedule_origin": str(match.get("origin") or ""),
            "elevation_semantics": str(match.get("elevation_semantics") or "") or None,
            "elevation_components": [
                dict(item) for item in (match.get("elevation_components") or [])
            ],
            "evidence_refs": list(match.get("evidence_refs") or []),
            "reason": str(match.get("formula") or match.get("reason") or ""),
        }
    return resolved


def schedule_derived_candidates(
    schedule: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """给标高解析候选池的 derived_value 白名单条目。"""

    candidates: list[dict[str, Any]] = []
    for item in schedule.get("derived_elevations") or []:
        text = str(item.get("reason") or item.get("formula") or "")
        drawing_number = str(item.get("drawing_number") or "unknown")
        candidates.append(
            {
                "candidate_id": "level-elevation-candidate:"
                + _digest("storey-height|" + text + "|" + drawing_number),
                "drawing_number": drawing_number,
                "sheet_title": "",
                "sheet_role": "general_notes",
                "view_type": "general_notes",
                "reading_phase": "design_notes_text",
                "reading_sequence": 1,
                "source_kind": "storey_height_derived",
                "text": text,
                "evidence_refs": list(item.get("evidence_refs") or []),
                "derived_value": float(item["elevation_m"]),
                "derivation": str(item.get("formula") or ""),
            }
        )
    return candidates


def _harvest_notes(documents_dir: Path) -> dict[str, Any]:
    hits: list[dict[str, Any]] = []
    for record in _iter_text_records(documents_dir):
        text = _normalise(record["text"])
        if (
            "层" not in text
            and INDOOR_OUTDOOR_RE.search(text) is None
            and BUILDING_HEIGHT_RE.search(text) is None
        ):
            continue
        if not (
            UNIFORM_HEIGHT_RE.search(text)
            or NAMED_HEIGHT_RE.search(text)
            or ABOVE_GROUND_RE.search(text)
            or INDOOR_OUTDOOR_RE.search(text)
            or BUILDING_HEIGHT_RE.search(text)
        ):
            continue
        if len(text) > 240:
            continue
        parsed = _parse_note_clause(text)
        if parsed is None:
            continue
        for height in parsed.get("heights") or []:
            height["evidence_refs"] = list(record.get("evidence_refs") or [])
        hits.append({**parsed, **record})
    if not hits:
        return {"status": "missing", "source_text": None, "heights": []}

    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for hit in hits:
        grouped.setdefault(str(hit.get("drawing_number") or "unknown"), []).append(hit)
    merged = [_merge_note_hits(items) for items in grouped.values()]
    # 同一说明页可能把一个条款拆成数行；先按页合并，再取信息最完整的一页。
    merged.sort(
        key=lambda item: (
            len(item.get("heights") or []),
            1 if item.get("storey_count") else 0,
            1 if item.get("uniform_height_m") is not None else 0,
        ),
        reverse=True,
    )
    return {"status": "harvested", **merged[0]}


def _merge_note_hits(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    texts = list(dict.fromkeys(str(item.get("text") or "") for item in items if item.get("text")))
    heights: dict[tuple[str, str, float], dict[str, Any]] = {}
    for item in items:
        for height in item.get("heights") or []:
            label = str(height.get("label") or "")
            semantics = str(
                height.get("height_semantics") or "architectural_storey_height"
            )
            value = _to_float(height.get("height_m"))
            if not label or value is None:
                continue
            key = (label, semantics, value)
            existing = heights.setdefault(
                key,
                {
                    "label": label,
                    "height_m": value,
                    "height_semantics": semantics,
                    "evidence_refs": [],
                },
            )
            existing["evidence_refs"] = _merge_refs(
                [existing["evidence_refs"], height.get("evidence_refs") or []]
            )

    def _single_value(field: str) -> Any:
        values = list(
            dict.fromkeys(
                item.get(field)
                for item in items
                if item.get(field) is not None
            )
        )
        return values[0] if len(values) == 1 else None

    return {
        "source_text": "；".join(texts),
        "drawing_number": str(items[0].get("drawing_number") or "unknown"),
        "evidence_refs": _merge_refs(
            [item.get("evidence_refs") or [] for item in items]
        ),
        "storey_count": _single_value("storey_count"),
        "uniform_height_m": _single_value("uniform_height_m"),
        "heights": list(heights.values()),
        "building_height_m": _single_value("building_height_m"),
        "indoor_outdoor_diff_m": _single_value("indoor_outdoor_diff_m"),
    }


def _parse_note_clause(text: str) -> dict[str, Any] | None:
    above = ABOVE_GROUND_RE.search(text)
    if above is not None and not any(
        token in text for token in ("建筑", "本工程", "本子项", "房屋", "层数", "共")
    ):
        above = None
    storey_count = _chinese_or_digit_count(above.group(1) if above else None)
    uniform_match = UNIFORM_HEIGHT_RE.search(text)
    uniform = _to_float(uniform_match.group(1) if uniform_match else None)
    heights: list[dict[str, Any]] = []
    height_semantics = _storey_height_semantics(text)
    for match in NAMED_HEIGHT_RE.finditer(text):
        heights.append(
            {
                "label": _canonical_storey_label(match.group(1)),
                "height_m": _to_float(match.group(2)),
                "height_semantics": height_semantics,
            }
        )
    if uniform is not None and storey_count and not heights:
        heights = [
            {
                "label": _storey_label(index),
                "height_m": uniform,
                "height_semantics": height_semantics,
            }
            for index in range(1, storey_count + 1)
        ]
    indoor_match = INDOOR_OUTDOOR_RE.search(text)
    indoor = None
    if indoor_match:
        indoor = _to_float(indoor_match.group(1) or indoor_match.group(2))
    building_match = BUILDING_HEIGHT_RE.search(text)
    building_height = _to_float(building_match.group(1) if building_match else None)
    if (
        storey_count is None
        and not heights
        and uniform is None
        and building_height is None
        and indoor is None
    ):
        return None
    return {
        "storey_count": storey_count,
        "uniform_height_m": uniform,
        "heights": heights,
        "building_height_m": building_height,
        "indoor_outdoor_diff_m": indoor,
    }


def _harvest_column_ladder(documents_dir: Path) -> dict[str, Any]:
    segments: list[dict[str, Any]] = []
    for record in _read_jsonl(documents_dir / "documents.jsonl"):
        if record.get("object_type") != "Sheet":
            continue
        title = _normalise(str(record.get("title") or ""))
        match = LADDER_SEGMENT_RE.match(title.replace(" ", ""))
        if match is None:
            continue
        low_text = match.group("low").replace("−", "-")
        high = float(match.group("high").replace("−", "-"))
        evidence_refs = _source_record_refs(record.get("source_refs"))
        if not evidence_refs:
            continue
        segments.append(
            {
                "drawing_number": str(record.get("drawing_number") or ""),
                "title": title,
                "low": None if low_text == "基础顶" else float(low_text),
                "low_text": low_text,
                "high": high,
                "evidence_refs": evidence_refs,
            }
        )
    if not segments:
        return {"status": "missing", "segments": [], "tops": []}
    segments.sort(key=lambda item: item["high"])
    if len(segments) >= 2:
        for previous, current in zip(segments, segments[1:]):
            if current["low"] is None or abs(current["low"] - previous["high"]) > 1e-6:
                return {
                    "status": "broken_chain",
                    "segments": segments,
                    "tops": [item["high"] for item in segments],
                }
    return {
        "status": "harvested",
        "starts_at_foundation_top": segments[0]["low_text"] == "基础顶",
        "bottom_elevation_m": segments[0]["low"],
        "segments": segments,
        "tops": [item["high"] for item in segments],
        "evidence_refs": _merge_refs(item["evidence_refs"] for item in segments),
    }


def _harvest_sheet_height_ranges(documents_dir: Path) -> list[dict[str, Any]]:
    """收割图面 ``h=13.500~18.000`` / ``h=18.000`` 这类带小数的标高标注。

    整数 ``h=500`` / ``h=110`` 是截面或板厚，不收。只收带两位及以上小数的
    标高，避免和平法厚度相混。
    """

    sheet_meta = {
        str(record["sheet_id"]): record
        for record in _read_jsonl(documents_dir / "documents.jsonl")
        if record.get("object_type") == "Sheet" and record.get("sheet_id")
    }
    harvested: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for record in _iter_text_records(documents_dir):
        compact = _normalise(record["text"])
        range_match = SHEET_HEIGHT_RANGE_RE.search(compact)
        single_match = None if range_match else SHEET_HEIGHT_SINGLE_RE.search(compact)
        if range_match is None and single_match is None:
            continue
        drawing_number = str(record.get("drawing_number") or "")
        title = ""
        for sheet in sheet_meta.values():
            if str(sheet.get("drawing_number") or "") == drawing_number:
                title = _normalise(str(sheet.get("title") or ""))
                break
        name_match = STOREY_NAME_RE.search(title)
        if range_match:
            low = _to_float(range_match.group(1))
            high = _to_float(range_match.group(2))
            if low is None or high is None:
                continue
            low, high = (low, high) if low <= high else (high, low)
            expression = f"{_fmt(low)}~{_fmt(high)}"
            elevation = high
        else:
            elevation = _to_float(single_match.group(1))
            if elevation is None:
                continue
            low = high = None
            expression = _fmt(elevation)
        key = (drawing_number, expression)
        if key in seen:
            continue
        seen.add(key)
        harvested.append(
            {
                "drawing_number": drawing_number,
                "title": title,
                "storey_name": (
                    _canonical_storey_label(name_match.group(1))
                    if name_match
                    else None
                ),
                "scope_expression": expression,
                "low_m": low,
                "high_m": high,
                "elevation_m": elevation,
                "source_text": record["text"],
                "evidence_refs": list(record.get("evidence_refs") or []),
            }
        )
    return harvested


def _harvest_storey_names(documents_dir: Path) -> list[str]:
    names: list[str] = []
    for record in _read_jsonl(documents_dir / "documents.jsonl"):
        if record.get("object_type") != "Sheet":
            continue
        title = _normalise(str(record.get("title") or ""))
        match = STOREY_NAME_RE.search(title)
        if match is None:
            continue
        name = _canonical_storey_label(match.group(1))
        if name not in names:
            names.append(name)
    return names


def _harvest_architectural_plan_datums(
    documents_dir: Path,
) -> list[dict[str, Any]]:
    """收割与单一楼层平面明确绑定的 ``±0.000`` 建筑基准。

    只认非结构类的单楼层平面图，且数值必须在该 Sheet 的标注中
    以 ``±0.000`` 或 CAD 控制码 ``%%P0.000`` 逐字出现。普通的
    ``0.000``、立剖面或合并楼层平面都不会被当成楼层底标高。
    """

    sheets: dict[str, dict[str, Any]] = {}
    for record in _read_jsonl(documents_dir / "documents.jsonl"):
        if record.get("object_type") != "Sheet" or not record.get("sheet_id"):
            continue
        title = _normalise(str(record.get("title") or ""))
        level_name = _single_architectural_plan_storey(title)
        if level_name is None:
            continue
        sheets[str(record["sheet_id"])] = {
            "level_name": level_name,
            "drawing_number": str(record.get("drawing_number") or "unknown"),
            "title": title,
            "sheet_evidence_refs": _source_record_refs(record.get("source_refs")),
        }
    if not sheets:
        return []

    grouped: dict[str, dict[str, Any]] = {}
    for record in _read_jsonl(documents_dir / "annotations.jsonl"):
        sheet_ref = str(record.get("sheet_ref") or "")
        sheet = sheets.get(sheet_ref)
        if sheet is None:
            continue
        text = _normalise(str(record.get("text") or ""))
        match = ARCHITECTURAL_PLAN_DATUM_RE.fullmatch(text)
        if match is None:
            continue
        value = _to_float(match.group("value"))
        if value is None:
            continue
        entry = grouped.setdefault(
            sheet_ref,
            {
                **sheet,
                "sheet_ref": sheet_ref,
                "elevation_m": value,
                "elevation_semantics": "architectural_finished_floor_elevation",
                "source_texts": [],
                "evidence_refs": list(sheet.get("sheet_evidence_refs") or []),
                "occurrence_count": 0,
            },
        )
        if abs(float(entry["elevation_m"]) - value) > 1e-9:
            # 该分支保留给将来放宽非零 ± 标注语法时的冲突守卫。
            entry["status"] = "conflict"
            continue
        entry["occurrence_count"] += 1
        if text not in entry["source_texts"]:
            entry["source_texts"].append(text)
        entry["evidence_refs"] = _merge_refs(
            [
                entry["evidence_refs"],
                _source_record_refs(record.get("source_refs")),
            ]
        )

    harvested: list[dict[str, Any]] = []
    for entry in grouped.values():
        if entry.get("status") == "conflict" or not entry.get("evidence_refs"):
            continue
        entry.pop("sheet_evidence_refs", None)
        entry["status"] = "resolved"
        harvested.append(entry)
    return sorted(
        harvested,
        key=lambda item: (str(item["drawing_number"]), str(item["level_name"])),
    )


def _single_architectural_plan_storey(title: str) -> str | None:
    compact = _normalise(title)
    # 一张 Sheet/View 的标题并列多个平面时，整页 annotation 无法证明
    # ``±0.000`` 属于哪一个子平面；必须等后续 View 级切分，不能按图签
    # 中第一个楼层名绑定。
    if compact.count("平面图") != 1:
        return None
    if any(token in compact for token in STRUCTURAL_PLAN_TITLE_TOKENS):
        return None
    if COMBINED_STOREY_PLAN_RE.search(compact):
        return None
    matches = {
        _canonical_storey_label(match.group(1))
        for match in STOREY_NAME_RE.finditer(compact)
    }
    return next(iter(matches)) if len(matches) == 1 else None


def _harvest_storey_table(documents_dir: Path) -> dict[str, Any]:
    """从 16G101 层高表标准块的标注空间邻域收割行，不依赖表格重建。"""

    annotations = _annotation_points(documents_dir)
    headers = [
        item for item in annotations if STOREY_TABLE_TITLE in item["text"]
    ]
    parsed: list[dict[str, Any]] = []
    for header in headers:
        cluster = _parse_storey_table_cluster(header, annotations)
        if cluster is not None:
            parsed.append(cluster)
    if not parsed:
        return {"status": "missing", "rows": [], "embedment": None}
    parsed.sort(
        key=lambda item: (
            sum(1 for row in item["rows"] if row.get("elevation_m") is not None),
            sum(1 for row in item["rows"] if row.get("height_m") is not None),
        ),
        reverse=True,
    )
    best = parsed[0]
    return {
        "status": "harvested",
        "drawing_number": best.get("drawing_number"),
        "embedment": best.get("embedment"),
        "copy_count": len(parsed),
        "rows": best["rows"],
        "evidence_refs": best.get("evidence_refs") or [],
    }


def _annotation_points(documents_dir: Path) -> list[dict[str, Any]]:
    sheet_by_ref = _sheet_numbers(documents_dir)
    points: list[dict[str, Any]] = []
    for record in _read_jsonl(documents_dir / "annotations.jsonl"):
        text = str(record.get("text") or "").strip()
        bbox = record.get("bbox")
        if not text or not isinstance(bbox, Sequence) or len(bbox) < 4:
            continue
        points.append(
            {
                "text": text,
                "sheet_ref": str(record.get("sheet_ref") or ""),
                "cx": (float(bbox[0]) + float(bbox[2])) / 2.0,
                "cy": (float(bbox[1]) + float(bbox[3])) / 2.0,
                "drawing_number": sheet_by_ref.get(
                    str(record.get("sheet_ref") or ""), "unknown"
                ),
                "evidence_refs": _source_record_refs(record.get("source_refs")),
            }
        )
    return points


def _parse_storey_table_cluster(
    header: Mapping[str, Any],
    annotations: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    nearby = [
        item
        for item in annotations
        if item["sheet_ref"] == header["sheet_ref"]
        and abs(item["cx"] - header["cx"]) <= 2800
        and -1600 <= (item["cy"] - header["cy"]) <= 5500
    ]
    columns: dict[str, float] = {}
    embedment = None
    for item in nearby:
        compact = _normalise(item["text"])
        embed_match = EMBEDMENT_RE.search(item["text"])
        if embed_match:
            embedment = embed_match.group(1).rstrip("。；; ")
        if compact in {"楼层"}:
            columns["floor"] = item["cx"]
        elif compact.startswith("标高") and STOREY_TABLE_TITLE not in item["text"]:
            columns["elevation"] = item["cx"]
        elif compact.startswith("层高"):
            columns["height"] = item["cx"]
    if "floor" not in columns or "elevation" not in columns:
        return None

    body = [
        item
        for item in nearby
        if item["cy"] > header["cy"] + 1400
        and STOREY_TABLE_TITLE not in item["text"]
        and not _normalise(item["text"]).startswith(("标高", "层高", "楼层"))
        and "混凝土" not in item["text"]
        and item["text"] not in {"梁、板", "墙、柱", "和构件砼等级"}
    ]
    rows = _cluster_table_rows(body, columns)
    if not any(row.get("elevation_m") is not None for row in rows):
        return None
    evidence = _merge_refs(
        [header.get("evidence_refs") or []]
        + [row.get("evidence_refs") or [] for row in rows]
    )
    return {
        "drawing_number": header.get("drawing_number"),
        "embedment": embedment,
        "rows": rows,
        "evidence_refs": evidence,
    }


def _cluster_table_rows(
    items: Sequence[Mapping[str, Any]],
    columns: Mapping[str, float],
) -> list[dict[str, Any]]:
    ordered = sorted(items, key=lambda item: item["cy"])
    bands: list[list[Mapping[str, Any]]] = []
    for item in ordered:
        if bands and item["cy"] - bands[-1][-1]["cy"] <= 180:
            bands[-1].append(item)
        else:
            bands.append([item])

    rows: list[dict[str, Any]] = []
    for band in bands:
        label = None
        elevation = None
        height = None
        refs: list[str] = []
        for item in band:
            column = _nearest_table_column(item["cx"], columns)
            compact = _normalise(item["text"])
            refs.extend(item.get("evidence_refs") or [])
            if column == "floor":
                label = _table_label(item["text"]) or label
            elif column == "elevation" and TABLE_NUMBER_RE.match(compact):
                elevation = _to_float(compact)
            elif (
                column == "height"
                and TABLE_NUMBER_RE.match(compact)
                and compact not in NON_HEIGHT_TOKENS
            ):
                height = _to_float(compact)
            elif column is None and label is None:
                label = _table_label(item["text"]) or label
        if label is None:
            continue
        if elevation is None and height is None and label != "基础顶":
            continue
        rows.append(
            {
                "label": label,
                "elevation_m": elevation,
                "height_m": height,
                "evidence_refs": _merge_refs([refs]),
            }
        )
    return rows


def _nearest_table_column(
    x: float,
    columns: Mapping[str, float],
    max_dist: float = 450.0,
) -> str | None:
    best_name = None
    best_dist = max_dist
    for name, column_x in columns.items():
        dist = abs(x - column_x)
        if dist < best_dist:
            best_name = name
            best_dist = dist
    return best_name


def _table_label(text: str) -> str | None:
    compact = _normalise(text)
    if compact in {"基础顶"}:
        return "基础顶"
    if compact in {"屋面", "RF", "rf"}:
        return "屋面"
    if compact == "飘架层":
        return "飘架层"
    if compact.isdigit():
        index = int(compact)
        if index >= 1:
            return _storey_label(index)
    named = STOREY_NAME_RE.fullmatch(compact)
    if named:
        return _canonical_storey_label(named.group(1))
    return None


def _synthesize(
    notes: Mapping[str, Any],
    ladder: Mapping[str, Any],
    names: Sequence[str],
    table: Mapping[str, Any] | None = None,
    sheet_ranges: Sequence[Mapping[str, Any]] | None = None,
    architectural_plan_datums: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    table = table or {}
    sheet_ranges = list(sheet_ranges or [])
    architectural_plan_datums = list(architectural_plan_datums or [])
    table_rows = [
        item
        for item in (table.get("rows") or [])
        if item.get("label")
    ]
    heights = [
        item
        for item in (notes.get("heights") or [])
        if item.get("height_m") is not None
    ]
    tops = [float(value) for value in (ladder.get("tops") or [])]
    rows: list[dict[str, Any]] = []
    if table_rows:
        for item in table_rows:
            if item["label"] == "基础顶" and item.get("elevation_m") is None:
                continue
            top = None
            if item.get("elevation_m") is not None and item.get("height_m") is not None:
                top = round(float(item["elevation_m"]) + float(item["height_m"]), 6)
            rows.append(
                {
                    "storey_label": item["label"],
                    "storey_height_m": item.get("height_m"),
                    "height_semantics": "structural_storey_height",
                    "floor_elevation_m": item.get("elevation_m"),
                    "structural_top_m": top,
                    "origin": "storey_table",
                }
            )
    else:
        for index, item in enumerate(heights):
            top = tops[index] if index < len(tops) else None
            rows.append(
                {
                    "storey_label": item["label"],
                    "storey_height_m": item["height_m"],
                    "height_semantics": str(
                        item.get("height_semantics")
                        or "architectural_storey_height"
                    ),
                    "structural_top_m": top,
                    "origin": (
                        "notes_clause" if top is None else "notes_and_column_ladder"
                    ),
                }
            )

    derived: list[dict[str, Any]] = []
    note_refs = list(notes.get("evidence_refs") or [])
    ladder_refs = list(ladder.get("evidence_refs") or [])
    table_refs = list(table.get("evidence_refs") or [])
    merged_refs = _merge_refs([note_refs, ladder_refs, table_refs])
    drawing_number = str(
        table.get("drawing_number") or notes.get("drawing_number") or ""
    )
    if ladder.get("segments"):
        drawing_number = drawing_number or str(
            ladder["segments"][0].get("drawing_number") or ""
        )

    for item in table_rows:
        if item.get("elevation_m") is None:
            continue
        kind = _level_kind_for(item["label"])
        derived.append(
            {
                "level_name": item["label"],
                "level_kind": kind,
                "elevation_m": float(item["elevation_m"]),
                "formula": f"storey_table = {_fmt(item['elevation_m'])}",
                "reason": (
                    f"结构层楼面标高表给出{item['label']}标高"
                    f"{_fmt(item['elevation_m'])}。"
                ),
                "evidence_refs": list(item.get("evidence_refs") or table_refs),
                "drawing_number": drawing_number,
                "origin": "storey_table",
            }
        )
    first_floor = next(
        (
            item["elevation_m"]
            for item in table_rows
            if item["label"] == "一层" and item.get("elevation_m") is not None
        ),
        None,
    )
    embedment = _normalise(str(table.get("embedment") or ""))
    if (
        first_floor is not None
        and embedment == "基础顶"
        and not any(item["level_name"] == "基础顶" for item in derived)
    ):
        derived.append(
            {
                "level_name": "基础顶",
                "level_kind": "structural_datum",
                "elevation_m": float(first_floor),
                "formula": f"embedment_foundation_top = {_fmt(first_floor)}",
                "reason": (
                    f"层高表嵌固部位为基础顶，且一层结构楼面为"
                    f"{_fmt(first_floor)}，基础顶与一层同标高。"
                ),
                "evidence_refs": table_refs or merged_refs,
                "drawing_number": drawing_number,
                "origin": "storey_table_embedment",
            }
        )

    # 多高层 + 柱图从基础顶起段：基础顶 = 第一段顶 − 一层层高。
    # 单层工程的基础顶常是承台顶，与一层层高不相等，不自动落定。
    first_height = heights[0]["height_m"] if heights else notes.get("uniform_height_m")
    storey_count = notes.get("storey_count") or len(heights)
    already = {item["level_name"] for item in derived}
    if (
        ladder.get("starts_at_foundation_top")
        and tops
        and first_height is not None
        and (storey_count or 0) >= 2
        and "基础顶" not in already
    ):
        foundation = round(float(tops[0]) - float(first_height), 6)
        derived.append(
            {
                "level_name": "基础顶",
                "level_kind": "structural_datum",
                "elevation_m": foundation,
                "formula": f"{_fmt(tops[0])} - {_fmt(first_height)} = {_fmt(foundation)}",
                "reason": (
                    f"总说明一层层高{_fmt(first_height)}m，柱配筋图首段顶"
                    f"{_fmt(tops[0])}，基础顶 = {_fmt(tops[0])} - {_fmt(first_height)}"
                    f" = {_fmt(foundation)}。"
                ),
                "evidence_refs": merged_refs,
                "drawing_number": drawing_number,
            }
        )
        if (
            "一层" not in already
            and (
                "一层" in {item["label"] for item in heights} or "一层" in names
            )
        ):
            derived.append(
                {
                    "level_name": "一层",
                    "level_kind": "semantic_storey_level",
                    "elevation_m": foundation,
                    "formula": f"foundation_top = {_fmt(foundation)}",
                    "reason": (
                        f"多高层柱图从基础顶起段且一层层高与首段顶相减，"
                        f"一层结构楼面与基础顶同为{_fmt(foundation)}。"
                    ),
                    "evidence_refs": merged_refs,
                    "drawing_number": drawing_number,
                }
            )

    # 柱图底端是显式标高时（-0.050~8.400），该值即一层结构楼面。
    bottom = ladder.get("bottom_elevation_m")
    already = {item["level_name"] for item in derived}
    if (
        bottom is not None
        and "一层" not in already
        and "一层" in {item["label"] for item in heights} | set(names)
    ):
        derived.append(
            {
                "level_name": "一层",
                "level_kind": "semantic_storey_level",
                "elevation_m": float(bottom),
                "formula": f"column_ladder_bottom = {_fmt(bottom)}",
                "reason": (
                    f"柱配筋图竖向范围下端点{_fmt(bottom)}作为一层结构楼面标高。"
                ),
                "evidence_refs": ladder_refs or merged_refs,
                "drawing_number": drawing_number,
            }
        )

    # 命名楼层 ↔ 柱图分段顶：一层顶=二层楼面=首段顶，依此类推。
    label_to_top = _bind_storey_tops(heights, tops, names)
    already = {item["level_name"] for item in derived}
    for label, elevation in label_to_top.items():
        if label in already:
            continue
        kind = "semantic_roof_level" if label == "屋面" else "semantic_storey_level"
        derived.append(
            {
                "level_name": label,
                "level_kind": kind,
                "elevation_m": float(elevation),
                "formula": f"column_ladder_top = {_fmt(elevation)}",
                "reason": (
                    f"柱配筋图竖向分段顶{_fmt(elevation)}对应{label}结构标高。"
                ),
                "evidence_refs": ladder_refs or merged_refs,
                "drawing_number": drawing_number,
            }
        )

    # 柱图只有一段底端标高时，用说明层高向上累加得到上一层/屋面。
    if bottom is not None and heights:
        already = {item["level_name"] for item in derived}
        running = float(bottom)
        for item in heights:
            running = round(running + float(item["height_m"]), 6)
            target = _next_level_name(item["label"])
            if item is heights[-1] and "屋面" in names:
                target = "屋面"
            if target in already:
                continue
            derived.append(
                {
                    "level_name": target,
                    "level_kind": (
                        "semantic_roof_level"
                        if target == "屋面"
                        else "semantic_storey_level"
                    ),
                    "elevation_m": running,
                    "formula": (
                        f"{_fmt(bottom)} + … + {_fmt(item['height_m'])}"
                        f" = {_fmt(running)}"
                    ),
                    "reason": (
                        f"一层楼面{_fmt(bottom)}按说明层高累加，"
                        f"得到{target}结构标高{_fmt(running)}。"
                    ),
                    "evidence_refs": merged_refs,
                    "drawing_number": drawing_number,
                }
            )
            already.add(target)

    already = {item["level_name"] for item in derived}
    for item in sheet_ranges:
        name = str(item.get("storey_name") or "")
        elevation = item.get("elevation_m")
        if not name or elevation is None or name in already:
            continue
        kind = (
            "semantic_roof_level"
            if name == "屋面"
            else "semantic_storey_level"
        )
        derived.append(
            {
                "level_name": name,
                "level_kind": kind,
                "elevation_m": float(elevation),
                "formula": f"sheet_height_annotation = {_fmt(elevation)}",
                "reason": (
                    f"{item.get('drawing_number') or ''}图面标注"
                    f"{item.get('source_text') or item.get('scope_expression')}，"
                    f"{name}结构标高取{_fmt(elevation)}。"
                ),
                "evidence_refs": list(item.get("evidence_refs") or []),
                "drawing_number": str(item.get("drawing_number") or drawing_number),
                "origin": "sheet_height_annotation",
            }
        )
        already.add(name)

    # 走到这里的标高都由结构层高表、柱图竖向链或结构图面 h= 标注
    # 建立。显式保留专业语义，避免建筑 L6 把同名 Level 静默当作
    # 建筑完成面；跨专业同值时由 schedule_resolutions 保留两个分量。
    for item in derived:
        item.setdefault("elevation_semantics", "structural_floor_elevation")

    architecture_derived, architecture_conflicts = (
        _derive_architectural_finished_floor_elevations(
            heights,
            names,
            architectural_plan_datums,
        )
    )
    derived.extend(architecture_derived)
    conflicts = _elevation_conflicts(derived, notes, ladder, table)
    conflicts.extend(architecture_conflicts)
    return rows, derived, conflicts


def _bind_storey_tops(
    heights: Sequence[Mapping[str, Any]],
    tops: Sequence[float],
    names: Sequence[str],
) -> dict[str, float]:
    """多段柱图：第 k 段顶 = 第 k+1 层楼面；最后一段顶 = 屋面。"""

    if len(tops) < 2:
        mapping: dict[str, float] = {}
        if tops and ("屋面" in names):
            mapping["屋面"] = float(tops[-1])
        return mapping
    mapping = {}
    storeys: dict[tuple[bool, int], str] = {}
    for value in [
        *(str(item.get("label") or "") for item in heights),
        *(str(name) for name in names),
    ]:
        parsed = _storey_ordinal(value)
        if parsed is None:
            continue
        is_basement, number = parsed
        storeys[(is_basement, number)] = _storey_label(
            number,
            basement=is_basement,
        )
    ordered_keys = sorted(
        storeys,
        key=lambda item: (0, -item[1]) if item[0] else (1, item[1]),
    )
    # 柱图首段顶对应已知最低层的上一层；若只出现二层等上部层名，
    # 没有证据说它是最低层，仍保留旧契约将首段顶绑到该层。
    if ordered_keys and (ordered_keys[0][0] or ordered_keys[0][1] == 1):
        ordered_keys = ordered_keys[1:]
    ordered_named = [storeys[key] for key in ordered_keys]
    for index, top in enumerate(tops[:-1]):
        if index < len(ordered_named):
            mapping[ordered_named[index]] = float(top)
    if "屋面" in names:
        mapping["屋面"] = float(tops[-1])
    return mapping


def _derive_architectural_finished_floor_elevations(
    heights: Sequence[Mapping[str, Any]],
    names: Sequence[str],
    datums: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """以已绑定楼层的建筑 ``±0.000`` 为锚点，按具名层高双向推导。

    图论边只由 ``architectural_storey_height`` 形成，结构层高表不参与。
    任一同名层高有多值时删除该边；多个锚点推导出不同标高时，
    该 Level 不升格并记入 conflicts。
    """

    if not datums:
        return [], []

    canonical_names = {
        _canonical_storey_label(str(name))
        for name in names
        if _canonical_storey_label(str(name))
    }
    height_items: dict[str, list[Mapping[str, Any]]] = {}
    for item in heights:
        semantics = str(item.get("height_semantics") or "architectural_storey_height")
        if semantics != "architectural_storey_height":
            continue
        label = _canonical_storey_label(str(item.get("label") or ""))
        value = _to_float(item.get("height_m"))
        if not label or value is None or value <= 0:
            continue
        canonical_names.add(label)
        height_items.setdefault(label, []).append(item)

    conflicts: list[dict[str, Any]] = []
    resolved_heights: dict[str, tuple[float, tuple[str, ...]]] = {}
    for label, items in height_items.items():
        values = {round(float(item["height_m"]), 6) for item in items}
        refs = _merge_refs(item.get("evidence_refs") or [] for item in items)
        if len(values) != 1:
            conflicts.append(
                {
                    "level_name": label,
                    "field": "storey_height_m",
                    "height_semantics": "architectural_storey_height",
                    "status": "conflict",
                    "alternatives_m": sorted(values),
                    "origin": "architectural_general_note",
                    "evidence_refs": refs,
                }
            )
            continue
        resolved_heights[label] = (values.pop(), tuple(refs))

    datum_items: dict[str, list[Mapping[str, Any]]] = {}
    for item in datums:
        if str(item.get("status") or "resolved") != "resolved":
            continue
        label = _canonical_storey_label(str(item.get("level_name") or ""))
        value = _to_float(item.get("elevation_m"))
        if not label or value is None:
            continue
        canonical_names.add(label)
        datum_items.setdefault(label, []).append(item)
    if not datum_items:
        return [], conflicts

    adjacency: dict[
        str,
        list[tuple[str, float, tuple[str, ...], str]],
    ] = {}
    for label, (height, refs) in resolved_heights.items():
        successor = _architectural_storey_successor(label, canonical_names)
        if successor is None:
            continue
        expression = f"{label}层高{_fmt(height)}m"
        adjacency.setdefault(label, []).append((successor, height, refs, expression))
        adjacency.setdefault(successor, []).append((label, -height, refs, expression))

    values_by_level: dict[str, dict[float, dict[str, Any]]] = {}
    for anchor_name, items in datum_items.items():
        anchor_values = {
            round(float(item["elevation_m"]), 6)
            for item in items
            if _to_float(item.get("elevation_m")) is not None
        }
        if len(anchor_values) != 1:
            conflicts.append(
                {
                    "level_name": anchor_name,
                    "field": "elevation_m",
                    "elevation_semantics": "architectural_finished_floor_elevation",
                    "status": "conflict",
                    "alternatives_m": sorted(anchor_values),
                    "origin": "architectural_plan_datum",
                    "evidence_refs": _merge_refs(
                        item.get("evidence_refs") or [] for item in items
                    ),
                }
            )
            continue
        anchor_value = anchor_values.pop()
        anchor_refs = tuple(
            _merge_refs(item.get("evidence_refs") or [] for item in items)
        )
        drawing_number = str(items[0].get("drawing_number") or "unknown")
        queue: list[tuple[str, float, tuple[str, ...], tuple[str, ...]]] = [
            (
                anchor_name,
                anchor_value,
                anchor_refs,
                (f"{anchor_name}平面显式基准={_fmt(anchor_value)}",),
            )
        ]
        visited: set[str] = set()
        while queue:
            level_name, elevation, refs, formula_parts = queue.pop(0)
            if level_name in visited:
                continue
            visited.add(level_name)
            rounded = round(elevation, 6)
            existing = values_by_level.setdefault(level_name, {}).setdefault(
                rounded,
                {
                    "evidence_refs": [],
                    "formula_parts": formula_parts,
                    "drawing_number": drawing_number,
                    "anchor_name": anchor_name,
                },
            )
            existing["evidence_refs"] = _merge_refs([existing["evidence_refs"], refs])
            for target, delta, edge_refs, expression in adjacency.get(level_name, []):
                if target in visited:
                    continue
                queue.append(
                    (
                        target,
                        round(elevation + delta, 6),
                        tuple(_merge_refs([refs, edge_refs])),
                        (*formula_parts, ("+" if delta >= 0 else "-") + expression),
                    )
                )

    derived: list[dict[str, Any]] = []
    for level_name, alternatives in values_by_level.items():
        if len(alternatives) != 1:
            conflicts.append(
                {
                    "level_name": level_name,
                    "field": "elevation_m",
                    "elevation_semantics": "architectural_finished_floor_elevation",
                    "status": "conflict",
                    "alternatives_m": sorted(alternatives),
                    "origin": "architectural_plan_datum_and_storey_height",
                    "evidence_refs": _merge_refs(
                        item.get("evidence_refs") or []
                        for item in alternatives.values()
                    ),
                }
            )
            continue
        elevation, item = next(iter(alternatives.items()))
        formula = " ".join(item["formula_parts"])
        direct = level_name == item["anchor_name"] and len(item["formula_parts"]) == 1
        derived.append(
            {
                "level_name": level_name,
                "level_kind": _level_kind_for(level_name),
                "elevation_m": elevation,
                "elevation_semantics": "architectural_finished_floor_elevation",
                "formula": formula,
                "reason": (
                    f"{level_name}建筑完成面标高由单楼层平面显式基准"
                    + ("直接给出。" if direct else "与具名建筑层高累加得到。")
                ),
                "evidence_refs": list(item["evidence_refs"]),
                "drawing_number": item["drawing_number"],
                "origin": (
                    "architectural_plan_datum"
                    if direct
                    else "architectural_plan_datum_and_storey_height"
                ),
            }
        )
    return derived, conflicts


def _architectural_storey_successor(
    label: str,
    known_names: set[str],
) -> str | None:
    parsed = _storey_ordinal(label)
    if parsed is None:
        return None
    is_basement, number = parsed
    if is_basement:
        expected = (True, number - 1) if number > 1 else (False, 1)
        return next(
            (name for name in known_names if _storey_ordinal(name) == expected),
            None,
        )
    expected = (False, number + 1)
    next_storey = next(
        (name for name in known_names if _storey_ordinal(name) == expected),
        None,
    )
    if next_storey is not None:
        return next_storey
    higher_storeys = [
        item_number
        for name in known_names
        for item_is_basement, item_number in [_storey_ordinal(name) or (True, -1)]
        if not item_is_basement and item_number > number
    ]
    if not higher_storeys and "屋面" in known_names:
        return "屋面"
    return None


def _storey_ordinal(value: str) -> tuple[bool, int] | None:
    match = re.fullmatch(
        rf"(?P<basement>地下)?(?P<number>[{STOREY_NUMBER_CHARS}\d]+)层",
        _canonical_storey_label(value),
    )
    if match is None:
        return None
    number = _chinese_integer(match.group("number"))
    if number is None or number <= 0:
        return None
    return bool(match.group("basement")), number


def _storey_label(number: int, *, basement: bool = False) -> str:
    """生成无固定层数上限的规范层名。

    当前图面语法支持到「百」；更大正整数保留十进制写法，仍能被
    ``STOREY_NUMBER_CHARS`` 中的数字分支稳定解析，因而不会重新引入上限。
    """

    if number <= 0:
        raise ValueError("storey number must be a positive integer")
    prefix = "地下" if basement else ""
    return f"{prefix}{_format_chinese_integer(number)}层"


def _format_chinese_integer(value: int) -> str:
    if value >= 1000:
        return str(value)
    digits = "零一二三四五六七八九"
    if value < 10:
        return digits[value]
    if value < 100:
        tens, ones = divmod(value, 10)
        prefix = "" if tens == 1 else digits[tens]
        return prefix + "十" + (digits[ones] if ones else "")
    hundreds, remainder = divmod(value, 100)
    result = digits[hundreds] + "百"
    if remainder == 0:
        return result
    if remainder < 10:
        result += "零"
    elif remainder < 20:
        result += "一"
    return result + _format_chinese_integer(remainder)


def _chinese_integer(value: str) -> int | None:
    if value.isdigit():
        return int(value)
    digits = {
        "零": 0,
        "〇": 0,
        "一": 1,
        "二": 2,
        "两": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
    }
    units = {"十": 10, "百": 100}
    total = 0
    current = 0
    for char in value:
        if char in digits:
            current = digits[char]
            continue
        unit = units.get(char)
        if unit is None:
            return None
        total += (current or 1) * unit
        current = 0
    return total + current if total or current else None


def _level_kind_for(label: str) -> str:
    if label == "基础顶":
        return "structural_datum"
    if label == "屋面":
        return "semantic_roof_level"
    return "semantic_storey_level"


def _elevation_conflicts(
    derived: Sequence[Mapping[str, Any]],
    notes: Mapping[str, Any],
    ladder: Mapping[str, Any],
    table: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """层高表与说明/柱图不一致时留痕，不以说明覆盖表。"""

    table_by_name = {
        item["label"]: item
        for item in (table.get("rows") or [])
        if item.get("elevation_m") is not None
    }
    conflicts: list[dict[str, Any]] = []
    derived_by_name: dict[str, list[Mapping[str, Any]]] = {}
    for item in derived:
        level_name = str(item.get("level_name") or "")
        if level_name and _to_float(item.get("elevation_m")) is not None:
            derived_by_name.setdefault(level_name, []).append(item)
    for level_name, items in derived_by_name.items():
        alternatives = sorted({round(float(item["elevation_m"]), 6) for item in items})
        if len(alternatives) <= 1:
            continue
        conflicts.append(
            {
                "level_name": level_name,
                "field": "elevation_m",
                "status": "conflict",
                "alternatives": [
                    {
                        "elevation_m": float(item["elevation_m"]),
                        "elevation_semantics": item.get("elevation_semantics"),
                        "origin": item.get("origin"),
                        "evidence_refs": list(item.get("evidence_refs") or []),
                    }
                    for item in items
                ],
                "reason": "same_level_has_multiple_elevation_semantics_or_values",
            }
        )
    bottom = ladder.get("bottom_elevation_m")
    if (
        bottom is not None
        and "一层" in table_by_name
        and abs(float(table_by_name["一层"]["elevation_m"]) - float(bottom)) > 0.02
    ):
        conflicts.append(
            {
                "level_name": "一层",
                "storey_table_m": table_by_name["一层"]["elevation_m"],
                "other_m": float(bottom),
                "other_origin": "column_ladder_bottom",
            }
        )
    note_heights = {
        item["label"]: item["height_m"]
        for item in (notes.get("heights") or [])
        if item.get("height_m") is not None
        and item.get("height_semantics") == "structural_storey_height"
    }
    for item in table.get("rows") or []:
        label = item.get("label")
        height = item.get("height_m")
        if label in note_heights and height is not None:
            if abs(float(height) - float(note_heights[label])) > 0.02:
                conflicts.append(
                    {
                        "level_name": label,
                        "field": "storey_height_m",
                        "height_semantics": "structural_storey_height",
                        "storey_table_m": height,
                        "other_m": note_heights[label],
                        "other_origin": "notes_clause",
                    }
                )
    return conflicts


def _next_level_name(label: str) -> str:
    parsed = _storey_ordinal(label)
    if parsed is None:
        return "屋面"
    is_basement, number = parsed
    if is_basement:
        if number > 1:
            return _storey_label(number - 1, basement=True)
        return _storey_label(1)
    return _storey_label(number + 1)


def _fuzzy_storey_match(
    names: Sequence[str],
    by_name: Mapping[str, Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    for name in names:
        for key, item in by_name.items():
            if key and key in name and name != key:
                name_label = _storey_label_in_text(name)
                key_label = _storey_label_in_text(key)
                if name_label and key_label and name_label != key_label:
                    continue
                # 「一层梁、板、柱施工图」含「一层」
                if key.endswith("层") or key in {"屋面", "基础顶"}:
                    return item
    return None


def _evidence_for_name(schedule: Mapping[str, Any], name: str) -> list[str]:
    refs: list[str] = []
    for item in schedule.get("derived_elevations") or []:
        if item.get("level_name") == name:
            refs.extend(item.get("evidence_refs") or [])
    refs.extend((schedule.get("notes") or {}).get("evidence_refs") or [])
    refs.extend((schedule.get("column_ladder") or {}).get("evidence_refs") or [])
    return _merge_refs([refs])


def _iter_text_records(documents_dir: Path) -> Iterable[dict[str, Any]]:
    annotations = documents_dir / "annotations.jsonl"
    if annotations.is_file():
        sheet_by_ref = _sheet_numbers(documents_dir)
        fragments: list[dict[str, Any]] = []
        for record in _read_jsonl(annotations):
            text = str(record.get("text") or "").strip()
            if not text:
                continue
            sheet_ref = str(record.get("sheet_ref") or "")
            item = {
                "text": text,
                "drawing_number": sheet_by_ref.get(sheet_ref, "unknown"),
                "evidence_refs": _source_record_refs(record.get("source_refs")),
            }
            yield item
            bbox = _text_bbox(record.get("bbox"))
            if bbox is not None:
                fragments.append({**item, "sheet_ref": sheet_ref, "bbox": bbox})
        yield from _joined_annotation_text_lines(fragments)
    notes = documents_dir.parent / "knowledge" / "notes_rules.json"
    if notes.is_file():
        try:
            payload = json.loads(notes.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            payload = {}
        for rule in payload.get("rules") or payload.get("notes") or []:
            text = str(rule.get("source_text") or rule.get("text") or "")
            if not text:
                continue
            yield {
                "text": text,
                "drawing_number": str(rule.get("drawing_number") or "unknown"),
                "evidence_refs": [
                    str(ref)
                    for ref in (rule.get("evidence_refs") or [])
                    if ref
                ],
            }


def _joined_annotation_text_lines(
    fragments: Sequence[Mapping[str, Any]],
) -> Iterable[dict[str, Any]]:
    """只在同页、同基线、相邻且拼接后满足层高语法时合并碎片。"""

    by_sheet: dict[str, list[Mapping[str, Any]]] = {}
    for fragment in fragments:
        by_sheet.setdefault(str(fragment.get("sheet_ref") or ""), []).append(fragment)
    for sheet_fragments in by_sheet.values():
        bands: list[dict[str, Any]] = []
        for fragment in sorted(
            sheet_fragments,
            key=lambda item: (_bbox_center_y(item), _bbox_left(item)),
        ):
            height = _bbox_height(fragment)
            center_y = _bbox_center_y(fragment)
            band = next(
                (
                    candidate
                    for candidate in bands
                    if abs(center_y - float(candidate["center_y"]))
                    <= 0.35 * max(height, float(candidate["height"]))
                ),
                None,
            )
            if band is None:
                bands.append(
                    {
                        "center_y": center_y,
                        "height": height,
                        "items": [fragment],
                    }
                )
                continue
            band["items"].append(fragment)
            count = len(band["items"])
            band["center_y"] = (
                float(band["center_y"]) * (count - 1) + center_y
            ) / count
            band["height"] = max(float(band["height"]), height)

        for band in bands:
            ordered = sorted(band["items"], key=_bbox_left)
            runs: list[list[Mapping[str, Any]]] = []
            for fragment in ordered:
                if not runs:
                    runs.append([fragment])
                    continue
                previous = runs[-1][-1]
                gap = _bbox_left(fragment) - _bbox_right(previous)
                max_gap = 6.0 * max(_bbox_height(previous), _bbox_height(fragment))
                if gap > max_gap:
                    runs.append([fragment])
                else:
                    runs[-1].append(fragment)
            for run in runs:
                for semantic_run in _minimal_storey_semantic_windows(run):
                    yield {
                        "text": "".join(
                            str(item.get("text") or "") for item in semantic_run
                        ),
                        "drawing_number": str(
                            semantic_run[0].get("drawing_number") or "unknown"
                        ),
                        "evidence_refs": _merge_refs(
                            [item.get("evidence_refs") or [] for item in semantic_run]
                        ),
                    }


def _minimal_storey_semantic_windows(
    run: Sequence[Mapping[str, Any]],
) -> list[Sequence[Mapping[str, Any]]]:
    candidates: list[tuple[int, int]] = []
    for start in range(len(run) - 1):
        for end in range(start + 2, len(run) + 1):
            text = "".join(str(item.get("text") or "") for item in run[start:end])
            if _is_storey_semantic_line(text):
                candidates.append((start, end))
                break
    minimal = [
        candidate
        for candidate in candidates
        if not any(
            other != candidate
            and candidate[0] <= other[0]
            and other[1] <= candidate[1]
            for other in candidates
        )
    ]
    return [run[start:end] for start, end in minimal]


def _is_storey_semantic_line(value: str) -> bool:
    text = _normalise(value)
    if (
        NAMED_HEIGHT_RE.search(text)
        or UNIFORM_HEIGHT_RE.search(text)
        or INDOOR_OUTDOOR_RE.search(text)
        or BUILDING_HEIGHT_RE.search(text)
    ):
        return True
    metric = re.search(r"[-+−]?\d+(?:\.\d+)?(?:m|米)", text, re.IGNORECASE)
    return bool(
        metric
        and ABOVE_GROUND_RE.search(text)
        and any(token in text for token in ("层数及高度", "建筑高度", "房屋高度"))
    )


def _text_bbox(value: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) < 4:
        return None
    numbers = [_to_float(item) for item in value[:4]]
    if any(item is None for item in numbers):
        return None
    left, bottom, right, top = (float(item) for item in numbers)
    if right <= left or top <= bottom:
        return None
    return left, bottom, right, top


def _bbox_left(item: Mapping[str, Any]) -> float:
    return float(item["bbox"][0])


def _bbox_right(item: Mapping[str, Any]) -> float:
    return float(item["bbox"][2])


def _bbox_height(item: Mapping[str, Any]) -> float:
    return float(item["bbox"][3]) - float(item["bbox"][1])


def _bbox_center_y(item: Mapping[str, Any]) -> float:
    return (float(item["bbox"][1]) + float(item["bbox"][3])) / 2.0


def _sheet_numbers(documents_dir: Path) -> dict[str, str]:
    path = documents_dir / "documents.jsonl"
    if not path.is_file():
        return {}
    return {
        str(record["sheet_id"]): str(record.get("drawing_number") or "")
        for record in _read_jsonl(path)
        if record.get("object_type") == "Sheet" and record.get("sheet_id")
    }


def _source_record_refs(source_refs: Any) -> list[str]:
    refs: list[str] = []
    for item in source_refs or ():
        if isinstance(item, Mapping):
            ref = item.get("source_record_id") or item.get("source_ref")
        else:
            ref = item
        if ref and str(ref) not in refs:
            refs.append(str(ref))
    return refs


def _merge_refs(groups: Iterable[Sequence[str]]) -> list[str]:
    merged: list[str] = []
    for group in groups:
        for ref in group:
            if ref and ref not in merged:
                merged.append(str(ref))
    return merged


from cdm_ir.core.io import iter_jsonl as _read_jsonl  # noqa: E402（IO 收敛到 core）


def _chinese_or_digit_count(value: str | None) -> int | None:
    if not value:
        return None
    count = _chinese_integer(value)
    return count if count is not None and count > 0 else None


def _to_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace("−", "-"))
    except ValueError:
        return None


def _fmt(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _normalise(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", "", text).strip()


def _canonical_storey_label(value: str) -> str:
    compact = _normalise(value).removeprefix("地上")
    match = re.fullmatch(
        rf"(?P<basement>地下)?(?P<number>[{STOREY_NUMBER_CHARS}\d]+)层",
        compact,
    )
    if match is None:
        return compact
    number = _chinese_integer(match.group("number"))
    if number is None or number <= 0:
        return compact
    return _storey_label(number, basement=bool(match.group("basement")))


def _storey_label_in_text(value: str) -> str | None:
    match = STOREY_NAME_RE.search(_normalise(value))
    return _canonical_storey_label(match.group(1)) if match else None


def _storey_height_semantics(value: str) -> str:
    compact = _normalise(value)
    if "结构层高" in compact or "结构楼层层高" in compact:
        return "structural_storey_height"
    return "architectural_storey_height"


def _digest(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:16]


MANIFEST = {
    "id": "storey_height",
    "title": "层高提取器",
    "discipline": "common",
    "grammar_layer": "discipline_notation",
    "depends_on": ("documents",),
    "consumes": ("documents",),
    "emits": ("storey_height",),
    "code_paths": ("cdm_ir/extractors/common/storey_height.py",),
    "overlay": None,
    "in_default_pipeline": False,
    "frozen_if_discipline": (),
    "status": "embedded",
    "entry": "collect_storey_height_schedule",
}
