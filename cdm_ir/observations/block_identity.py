"""功能块身份：页角样品命名，平面重复确认。

块名（GZ1 / ZH3）只是编码线索，不是规则。身份必须由图例区命名文字
给出假设，再由平面区 ≥2 次同构出现坐实。禁止按名前缀写构件类型表，
禁止就近文字回退。特征只描述内部实体的图形差。
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from cdm_ir.core.facts import load_cad_facts
from cdm_ir.core.io import write_jsonl
from cdm_ir.core.revision import revision_key
from cdm_ir.documents.contexts import load_sheet_contexts
from cdm_ir.evidence.block_census import (
    SCHEMA_VERSION,
    PACKAGE_KIND,
    MATURITY,
    block_index,
    build_definition_rows,
    census_public_row,
    collect_instances,
    collect_sheet_texts,
    composition_from_entities,
    composition_signature,
    functional_inserts,
    load_dispositions,
    mark_legend_instances,
)
from cdm_ir.observations.symbol_variants import select_legend_corner
from cdm_ir.primitives.view_collect import (
    bbox4,
    fill_missing_occurrence_bboxes,
    source_record_id,
)
from cdm_ir.spatial.line_buckets import (
    load_sheet_region_records,
    load_title_world_boxes,
)

RULE_ID = "block_identity"
MIN_PLAN_REPEAT = 2

STATUS_RESOLVED = "resolved"
STATUS_HYPOTHESIS = "hypothesis"
STATUS_UNRESOLVED = "unresolved"

REGION_PLAN = "结构信息区"
REGION_LEGEND = "图例区"

NOTE_MARKERS = ("。", "；", ";", "注：", "注:", "表示为")
CLAUSE_RE = re.compile(r"^\d+、")
NUMBER_RE = re.compile(r"^[-+±]?\d+(?:\.\d+)?$")
NAMING_MAX_LEN = 16


def is_legend_title(value: str) -> bool:
    compact = str(value or "").replace(" ", "")
    return "图例" in compact and len(compact) <= 24


def is_naming_text(value: str) -> bool:
    """图例座里的样品名。条款、说明句、纯数字不是命名。"""

    compact = str(value or "").replace(" ", "")
    if not compact or compact == "图例" or is_legend_title(compact):
        return False
    if len(compact) > NAMING_MAX_LEN:
        return False
    if any(marker in compact for marker in NOTE_MARKERS):
        return False
    if CLAUSE_RE.match(compact):
        return False
    if NUMBER_RE.fullmatch(compact):
        return False
    return True


def point_in_box(
    point: Sequence[float],
    box: Sequence[float],
) -> bool:
    return (
        float(box[0]) <= float(point[0]) <= float(box[2])
        and float(box[1]) <= float(point[1]) <= float(box[3])
    )


def item_center(item: Mapping[str, Any]) -> tuple[float, float] | None:
    center = item.get("center")
    if isinstance(center, Sequence) and not isinstance(center, (str, bytes)) and len(center) >= 2:
        return (float(center[0]), float(center[1]))
    bbox = item.get("bbox")
    if isinstance(bbox, Sequence) and not isinstance(bbox, (str, bytes)) and len(bbox) >= 4:
        return (
            (float(bbox[0]) + float(bbox[2])) / 2.0,
            (float(bbox[1]) + float(bbox[3])) / 2.0,
        )
    return None


def item_bbox(item: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    bbox = item.get("bbox")
    if isinstance(bbox, Sequence) and not isinstance(bbox, (str, bytes)) and len(bbox) == 4:
        try:
            return (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        except (TypeError, ValueError):
            return None
    return None


def legend_seats_from_titles(
    texts: Sequence[Mapping[str, Any]],
) -> list[tuple[float, float, float, float]]:
    """「图例」标题展开成样品座。不是就近文字搜索窗。"""

    seats: list[tuple[float, float, float, float]] = []
    for text in texts:
        if not is_legend_title(str(text.get("value") or "")):
            continue
        box = item_bbox(text)
        if box is None:
            continue
        width = max(box[2] - box[0], 1.0)
        height = max(box[3] - box[1], 1.0)
        seats.append(
            (
                box[0] - max(width * 2.0, 400.0),
                box[1] - max(height * 22.0, 2500.0),
                box[2] + max(width * 10.0, 4500.0),
                box[3] + max(height * 2.0, 400.0),
            )
        )
    return seats


def legend_seats(
    texts: Sequence[Mapping[str, Any]],
    hosts: Sequence[Mapping[str, Any]] = (),
    view_bbox: Sequence[float] | None = None,
) -> list[tuple[float, float, float, float]]:
    """有「图例」标题才开座。页角窗口只补已命名的图例页，不把平面角当就近窗。"""

    seats = legend_seats_from_titles(texts)
    if not seats:
        return []
    if view_bbox is not None and hosts:
        selected = select_legend_corner(view_bbox, texts, hosts)
        if selected is not None:
            seats.append(selected[1])
    return seats


def in_any_seat(
    point: Sequence[float] | None,
    seats: Sequence[Sequence[float]],
) -> bool:
    if point is None:
        return False
    return any(point_in_box(point, seat) for seat in seats)


def unique_inserts_beside(
    inserts: Sequence[Mapping[str, Any]],
    text_box: Sequence[float],
) -> list[Mapping[str, Any]]:
    """样品在命名文字旁且唯一。0 或 2+ 都不绑，不就近回退。"""

    hits = [
        item
        for item in inserts
        if _insert_beside_label(item, text_box)
    ]
    return hits


def _insert_beside_label(item: Mapping[str, Any], box: Sequence[float]) -> bool:
    center = item_center(item)
    if center is None:
        return False
    x, y = center
    min_x, min_y, max_x, max_y = (
        float(box[0]),
        float(box[1]),
        float(box[2]),
        float(box[3]),
    )
    width = max(max_x - min_x, 0.0)
    height = max(max_y - min_y, 0.0)
    if width < 10.0 and height < 10.0:
        return ((x - min_x) ** 2 + (y - min_y) ** 2) ** 0.5 <= 180.0
    pad_x = max(width * 2.5, 180.0)
    pad_y = max(height * 1.8, 180.0)
    in_band = (min_x - pad_x) <= x <= (max_x + pad_x) and (
        min_y - pad_y
    ) <= y <= (max_y + pad_y)
    inside = min_x <= x <= max_x and min_y <= y <= max_y
    return in_band and not inside


def pair_legend_hypotheses(
    texts: Sequence[Mapping[str, Any]],
    samples: Sequence[Mapping[str, Any]],
    seats: Sequence[Sequence[float]],
) -> dict[str, dict[str, Any]]:
    """图例座内：命名文字 → 唯一样品 → 该定义的身份假设。

    不扫平面就近文字。同一名称对上两个不同字则放弃。
    """

    if not seats:
        return {}
    seat_texts = [
        text
        for text in texts
        if is_naming_text(str(text.get("value") or ""))
        and in_any_seat(item_center(text), seats)
    ]
    seat_samples = [
        sample
        for sample in samples
        if in_any_seat(item_center(sample), seats)
    ]
    if not seat_texts or not seat_samples:
        return {}

    paired: dict[str, dict[str, Any]] = {}
    conflicts: set[str] = set()
    for text in seat_texts:
        box = item_bbox(text)
        if box is None:
            continue
        hits = unique_inserts_beside(seat_samples, box)
        if len(hits) != 1:
            continue
        name = str(hits[0].get("name") or "")
        if not name or name in conflicts:
            continue
        value = str(text.get("value") or "").strip()
        refs = [
            ref
            for ref in (
                text.get("source_record_id"),
                hits[0].get("source_record_id"),
            )
            if ref
        ]
        current = paired.get(name)
        if current is None:
            paired[name] = {
                "identity_text": value,
                "evidence_refs": refs,
                "sample_handle": hits[0].get("handle"),
            }
            continue
        if current["identity_text"] != value:
            conflicts.add(name)
            paired.pop(name, None)
    return paired


def resolve_identity(
    *,
    hypothesis: Mapping[str, Any] | None,
    plan_count: int,
    min_plan: int = MIN_PLAN_REPEAT,
) -> str:
    """图例命名是假设；平面 ≥2 次同构才 resolved。块名不够。"""

    named = bool(hypothesis and hypothesis.get("identity_text"))
    if named and plan_count >= min_plan:
        return STATUS_RESOLVED
    if named:
        return STATUS_HYPOTHESIS
    if plan_count >= min_plan:
        return STATUS_RESOLVED
    return STATUS_UNRESOLVED


def apply_identities(
    definitions: Sequence[Mapping[str, Any]],
    hypotheses: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in definitions:
        name = str(item.get("name") or "")
        hypothesis = hypotheses.get(name)
        status = resolve_identity(
            hypothesis=hypothesis,
            plan_count=int(item.get("plan_count") or 0),
        )
        row = dict(item)
        row["identity_status"] = status
        row["identity_text"] = (
            str(hypothesis["identity_text"]) if hypothesis else None
        )
        row["identity_rule"] = RULE_ID
        if hypothesis:
            row["legend_evidence_refs"] = list(hypothesis.get("evidence_refs") or [])
        rows.append(row)
    return rows


def identity_observation(
    row: Mapping[str, Any],
    *,
    revision: str,
    insert_handles: Sequence[str],
    internal_handles: Sequence[str],
) -> dict[str, Any] | None:
    """确认身份才落观察。凑不出 source-record 就诚实失败。"""

    if row.get("identity_status") != STATUS_RESOLVED:
        return None
    identity = str(row.get("identity_text") or "").strip()
    basis = "legend_sample_named"
    if not identity:
        signature = [str(item) for item in (row.get("composition_signature") or []) if item]
        identity = "+".join(signature)
        basis = "plan_isomorph_repeat"
    if not identity:
        return None
    refs = [
        source_record_id(revision, handle)
        for handle in (*insert_handles, *internal_handles)
        if handle
    ]
    refs.extend(str(item) for item in (row.get("legend_evidence_refs") or []) if item)
    refs = list(dict.fromkeys(refs))
    if not refs:
        return None
    return {
        "schema_version": "0.1.0",
        "object_type": "CandidateGroup",
        "candidate_kind": "block_identity",
        "status": STATUS_RESOLVED,
        "rule_id": RULE_ID,
        "block_name": row.get("name"),
        "identity": {
            "value": identity,
            "basis": basis,
            "plan_repeat": int(row.get("plan_count") or 0),
        },
        "composition": dict(row.get("composition") or {}),
        "composition_signature": list(row.get("composition_signature") or []),
        "instance_count": int(row.get("instance_count") or 0),
        "evidence_refs": refs,
        "recognition_basis": {
            "method": RULE_ID,
            "layer_as_hard_gate": False,
            "name_as_identity": False,
            "nearest_text": False,
        },
    }


def merge_hypotheses(
    per_sheet: Sequence[Mapping[str, Mapping[str, Any]]],
) -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    conflicts: set[str] = set()
    for table in per_sheet:
        for name, hypothesis in table.items():
            if name in conflicts:
                continue
            current = merged.get(name)
            if current is None:
                merged[name] = dict(hypothesis)
                continue
            if current.get("identity_text") != hypothesis.get("identity_text"):
                conflicts.add(name)
                merged.pop(name, None)
                continue
            refs = list(current.get("evidence_refs") or [])
            for ref in hypothesis.get("evidence_refs") or []:
                if ref not in refs:
                    refs.append(ref)
            current["evidence_refs"] = refs
    return merged


def run_project_block_census(
    *,
    documents_dir: str | Path,
    cad_ir_root: str | Path,
    sheet_regions_dir: str | Path,
    output_dir: str | Path,
    dispositions_path: str | Path | None = None,
    facts_root: str | Path | None = None,
    output_root: str | Path | None = None,
) -> dict[str, Any]:
    documents_path = Path(documents_dir).expanduser().resolve()
    cad_ir_path = Path(cad_ir_root).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)

    if dispositions_path is None:
        root = (
            Path(output_root).expanduser().resolve()
            if output_root
            else documents_path.parent
        )
        dispositions_path = root / "coverage" / "dispositions.jsonl"
    dispositions = load_dispositions(dispositions_path)

    revision = revision_key(facts_root, documents_path, cad_ir_path)
    facts = load_cad_facts(cad_ir_path)
    fill_missing_occurrence_bboxes(
        facts.occurrences,
        objects=facts.objects,
        geometries=facts.geometries,
        transforms=facts.transforms,
    )
    block_names, entities_by_owner = block_index(facts.objects)
    inserts = functional_inserts(facts.objects, block_names, dispositions)
    contexts = load_sheet_contexts(documents_path)
    region_by_drawing = load_sheet_region_records(sheet_regions_dir)
    title_by_sheet = load_title_world_boxes(documents_path)

    raw_instances = collect_instances(
        inserts,
        block_names=block_names,
        facts=facts,
        contexts=contexts,
        region_by_drawing=region_by_drawing,
        title_by_sheet=title_by_sheet,
        revision=revision,
    )
    texts_by_drawing = collect_sheet_texts(contexts, facts, revision)

    seats_by_drawing: dict[str, list[tuple[float, float, float, float]]] = {}
    sheet_hypotheses: list[dict[str, dict[str, Any]]] = []
    instances_by_drawing: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in raw_instances:
        instances_by_drawing[str(item.get("drawing_number") or "")].append(item)

    for context in contexts:
        drawing = str(context.get("drawing_number") or "")
        texts = texts_by_drawing.get(drawing, [])
        hosts = instances_by_drawing.get(drawing, [])
        seats = legend_seats(texts, hosts, bbox4(context.get("bbox")))
        seats_by_drawing[drawing] = seats
        sheet_hypotheses.append(pair_legend_hypotheses(texts, hosts, seats))

    instances = mark_legend_instances(raw_instances, seats_by_drawing)
    definitions = build_definition_rows(
        inserts,
        instances,
        block_names=block_names,
        entities_by_owner=entities_by_owner,
    )
    identified = apply_identities(definitions, merge_hypotheses(sheet_hypotheses))

    handles_by_name: dict[str, list[str]] = defaultdict(list)
    for insert in inserts:
        name = block_names.get(str(insert.get("definition_ref") or ""), "")
        handle = str(insert.get("handle") or "").upper()
        if name and handle and handle not in handles_by_name[name]:
            handles_by_name[name].append(handle)

    observations: list[dict[str, Any]] = []
    converted_inserts = 0
    for row in identified:
        name = str(row.get("name") or "")
        internals = [
            str(entity.get("handle") or "").upper()
            for entity in entities_by_owner.get(str(row.get("definition_ref") or ""), ())
            if entity.get("handle")
        ]
        observation = identity_observation(
            row,
            revision=revision,
            insert_handles=handles_by_name.get(name, ()),
            internal_handles=internals,
        )
        if observation is None:
            continue
        observations.append(observation)
        converted_inserts += int(row.get("instance_count") or 0)

    from cdm_ir.evidence.compat import (
        consumed_presenter_fingerprint,
        project_root_from_output_dir,
        stamp_page_contract,
        write_artifact_manifest,
    )

    census_rows = [
        stamp_page_contract(
            census_public_row(row),
            drawing_number=str(row.get("name") or "BLOCK"),
            revision_key=revision,
            members=(row,),
            schema_id="cdm.block_census/1.0.0",
        )
        for row in identified
    ]
    stamped_obs = [
        stamp_page_contract(
            {
                **row,
                "source_record_id": str((row.get("evidence_refs") or [None])[0] or ""),
            },
            drawing_number=str(row.get("block_name") or "BLOCK"),
            revision_key=revision,
            members=(row,),
            schema_id="cdm.block_identity_observation/1.0.0",
        )
        for row in observations
    ]
    write_jsonl(destination / "block_census.jsonl", census_rows)
    write_jsonl(destination / "observations.jsonl", stamped_obs)
    resolved = sum(
        1 for row in identified if row.get("identity_status") == STATUS_RESOLVED
    )
    summary = {
        "schema_version": SCHEMA_VERSION,
        "maturity": MATURITY,
        "package_kind": PACKAGE_KIND,
        "revision_key": revision,
        "definition_count": len(identified),
        "resolved_count": resolved,
        "converted_insert_count": converted_inserts,
        "insert_count": len(inserts),
        "in_default_pipeline": False,
    }
    project_root = project_root_from_output_dir(destination)
    consumed = consumed_presenter_fingerprint(project_root) if project_root else {}
    write_artifact_manifest(
        destination / "manifest.json",
        extractor_id="block_census",
        schema_ids=["cdm.block_census/1.0.0", "cdm.block_identity_observation/1.0.0"],
        artifact_path=destination / "observations.jsonl",
        consumed=consumed,
        extra=summary,
    )
    print(
        "[block_census] definitions=%s resolved=%s converted_inserts=%s"
        % (summary["definition_count"], resolved, converted_inserts),
        flush=True,
    )
    return summary

