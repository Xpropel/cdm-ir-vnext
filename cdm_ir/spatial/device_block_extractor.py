"""设备块身份引擎（通用）：普查 + 三路证据 + 逐实例裁决。

证据按强度排序，专业词法全部来自规则包（``disciplines/<x>/rules/
device_blocks``），引擎不含任何专业字符串：

1. **ATTRIB 直读**——实例属性值命中规则包的身份词法，观察直接成立，
   证据是 INSERT 与 ATTRIB 的规范 source-record / occurrence 引用。
2. **图例配对**——图例候选页的样品命名（「图例」标题开出的座内，
   命名文字旁的唯一样品；或样品自带的身份属性）只给簇一个假设；
   平面页 ≥MIN_PLAN_REPEAT 个自由实例重复确认才 resolved。座、
   唯一样品、冲突弃权的纪律与结施 ``observations.block_identity``
   同一套（依赖方向禁止 spatial→observations，这里按簇键重新实现，
   不共享代码；确认阈值语义一致）。
3. **重复阵列**——同簇实例在平面成规律阵列只作加分标记，不定身份。

块名只是编码：进观察时只作 ``block_name_hint`` 且标 weak。
绑不出身份的定义 status=unresolved 进普查表，不硬猜。

落盘纪律：普查表与裁决表不是具名观察，不得携带 citation 形态的
引用（``handle`` 字段、``cad:``/``source-record:`` 字符串），否则
coverage 会把未确认实例扫成 consumed；只有 observations.jsonl 里
resolved 的观察才写规范 evidence_refs。
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from cdm_ir.core.facts import load_cad_facts
from cdm_ir.core.io import write_json, write_jsonl
from cdm_ir.core.revision import revision_key
from cdm_ir.documents.contexts import load_sheet_contexts
from cdm_ir.primitives.view_collect import bbox4, collect_view_text_items, source_record_id
from cdm_ir.spatial.block_census import build_project_block_census

SCHEMA_VERSION = "0.1.0"
PACKAGE_KIND = "cdm-ir-device-block-extractor"
CANDIDATE_KIND = "device_block"

STATUS_RESOLVED = "resolved"
STATUS_HYPOTHESIS = "hypothesis"
STATUS_UNRESOLVED = "unresolved"
DEFAULT_MIN_PLAN_REPEAT = 2

VERDICT_RESOLVED = "resolved_device"
VERDICT_UNRESOLVED = "unresolved"
VERDICT_COMPONENT = "excluded_component"
VERDICT_FURNITURE = "excluded_frame_furniture"
VERDICT_LEGEND_SAMPLE = "excluded_legend_sample"

METHOD_ATTRIB = "attrib_direct"
METHOD_LEGEND = "legend_pairing"
METHOD_ISOMORPH = "plan_isomorph"
METHOD_LEGEND_SAMPLE = "legend_sample"

_SKIP_CHILD_DXF = frozenset({"BLOCK", "ENDBLK", "SEQEND", "POINT"})
_SKIP_3D_DXF = frozenset(
    {
        "3DFACE",
        "3DSOLID",
        "BODY",
        "REGION",
        "WIPEOUT",
        "VERTEX_2D",
        "VERTEX_MESH",
        "VERTEX_PFACE",
        "VERTEX_PFACE_FACE",
        "POLYLINE_MESH",
        "POLYLINE_PFACE",
    }
)

ARRAY_MIN_COUNT = 3
ARRAY_LINE_TOLERANCE = 0.02
ARRAY_SPACING_TOLERANCE = 0.2

#: 身份 kind 的强弱序（规则包可给出这些 kind；未列出的按 0 计）。
_IDENTITY_KIND_RANK = {"panel_tag": 2, "device_label": 1}

#: 「图例」标题（GB/T 50001 图例表注写）；座尺寸沿用结施块身份通道的标定。
_LEGEND_TITLE_MAX_LEN = 24


def device_rules_for_discipline(discipline: str | None):
    """按专业取设备块规则包；没有规则包的专业回 None（只出普查表）。

    惰性显式 import，同 ``annotation_kinds.vocabulary_for_discipline``。
    """

    key = str(discipline or "").strip().lower()
    if key == "electrical":
        from cdm_ir.disciplines.electrical.rules import device_blocks as rules

        return rules
    return None


def _min_plan_repeat(rules: Any) -> int:
    return int(getattr(rules, "MIN_PLAN_REPEAT", DEFAULT_MIN_PLAN_REPEAT))


def _instance_key(item: Mapping[str, Any]) -> str:
    return str(item.get("occurrence_id") or item.get("insert_source_id") or "")


def _identity_rank(kind: str) -> int:
    return _IDENTITY_KIND_RANK.get(str(kind or ""), 0)


def _public_id(value: Any) -> str:
    """落盘用的非 citation 形态 id：剥掉 ``cad:``，避免被引用扫描吃掉。"""

    return str(value or "").replace("cad:", "")


def best_attrib_identity(
    instance: Mapping[str, Any],
    rules: Any,
) -> tuple[dict[str, str], dict[str, Any]] | None:
    """一实例属性里最强的身份命中：(identity, 命中的 attrib 记录)。"""

    best: tuple[dict[str, str], dict[str, Any]] | None = None
    for attrib in instance.get("attribs") or ():
        identity = rules.classify_attrib_identity(str(attrib.get("text") or ""))
        if identity is None:
            continue
        if best is None or _identity_rank(identity["kind"]) > _identity_rank(
            best[0]["kind"]
        ):
            best = (identity, attrib)
    return best


def _observation_id(drawing: str, method: str, refs: Sequence[str], index: int) -> str:
    digest = hashlib.sha1("|".join(refs).encode("utf-8")).hexdigest()[:12]
    return f"device-block:{str(drawing).lower()}:{method}:{digest}:{index}"


def definition_child_refs(
    instance: Mapping[str, Any],
    definitions: Mapping[str, Mapping[str, Any]] | None,
    revision: str,
) -> list[str]:
    """已认定设备的定义子实体。图形是身份的一部分，不是就近搜索。"""

    if not definitions or not revision:
        return []
    record = definitions.get(str(instance.get("definition_ref") or ""))
    if record is None:
        return []
    name = str(record.get("name") or "")
    if name.startswith("*A") or name.startswith("*U"):
        # 字模 / 匿名动态壳：共享通道已判死，禁止把子实体抬成 consumed。
        return []
    composition = record.get("composition") or {}
    graphic = sum(
        int(count)
        for dxf, count in composition.items()
        if str(dxf).upper() not in _SKIP_CHILD_DXF | {"ATTDEF", "ATTRIB"} | _SKIP_3D_DXF
    )
    if graphic > 80:
        return []
    refs: list[str] = []
    for entity in record.get("entities") or ():
        dxf = str(entity.get("dxf") or "").upper()
        handle = str(entity.get("handle") or "")
        if not handle or dxf in _SKIP_CHILD_DXF or dxf in _SKIP_3D_DXF:
            continue
        refs.append(source_record_id(revision, handle))
    return refs


def _instance_attrib_refs(instance: Mapping[str, Any]) -> list[str]:
    """该 INSERT 自己的 ATTRIB。属主引用，不是就近文字。"""

    refs: list[str] = []
    for attrib in instance.get("attribs") or ():
        for key in ("source_record_id", "occurrence_id"):
            value = attrib.get(key)
            if value:
                refs.append(str(value))
    return refs


def nested_component_text_refs(
    instance: Mapping[str, Any],
    instances: Sequence[Mapping[str, Any]] | None,
    definitions: Mapping[str, Mapping[str, Any]] | None,
    revision: str,
    rules: Any = None,
) -> list[str]:
    """已认定设备出现路径下的嵌套 INSERT：其 ATTRIB 与定义 ATTDEF。

    属主是出现路径前缀，不是就近文字。*A / *U 字模不引用。
    """

    path = str(instance.get("occurrence_path") or "")
    if not path or not instances or not revision:
        return []
    prefix = path.rstrip("/") + "/"
    shell = getattr(rules, "is_anonymous_shell_name", None) if rules else None
    refs: list[str] = []
    seen_defs: set[str] = set()
    for child in instances:
        child_path = str(child.get("occurrence_path") or "")
        if not child_path.startswith(prefix):
            continue
        record = (definitions or {}).get(str(child.get("definition_ref") or ""))
        name = str((record or {}).get("name") or "")
        if name.startswith("*A") or name.startswith("*U"):
            continue
        if shell is not None and shell(name):
            continue
        refs.extend(_instance_attrib_refs(child))
        def_ref = str(child.get("definition_ref") or "")
        if not record or def_ref in seen_defs:
            continue
        seen_defs.add(def_ref)
        for entity in record.get("entities") or ():
            dxf = str(entity.get("dxf") or "").upper()
            handle = str(entity.get("handle") or "")
            if dxf != "ATTDEF" or not handle:
                continue
            refs.append(source_record_id(revision, handle))
    return refs


def _instance_observation(
    instance: Mapping[str, Any],
    *,
    identity: Mapping[str, str],
    method: str,
    rule_id: str,
    extra_refs: Sequence[str] = (),
    index: int = 0,
    definitions: Mapping[str, Mapping[str, Any]] | None = None,
    revision: str = "",
    semantic: str | None = None,
    instances: Sequence[Mapping[str, Any]] | None = None,
    rules: Any = None,
) -> dict[str, Any]:
    refs = [
        str(ref)
        for ref in (
            instance.get("source_record_id"),
            instance.get("occurrence_id"),
            *extra_refs,
            *_instance_attrib_refs(instance),
            *nested_component_text_refs(
                instance, instances, definitions, revision, rules
            ),
            *definition_child_refs(instance, definitions, revision),
        )
        if ref
    ]
    refs = list(dict.fromkeys(refs))
    drawing = str(instance.get("drawing_number") or "")
    identity_out = {
        "value": str(identity.get("value") or ""),
        "kind": str(identity.get("kind") or ""),
        "basis": str(identity.get("basis") or ""),
    }
    if semantic:
        identity_out["semantic_kind"] = semantic
    return {
        "schema_version": SCHEMA_VERSION,
        "object_type": "CandidateGroup",
        "candidate_kind": CANDIDATE_KIND,
        "observation_id": _observation_id(drawing, method, refs, index),
        "status": STATUS_RESOLVED,
        "rule_id": rule_id,
        "method": method,
        "identity": identity_out,
        "drawing_number": drawing,
        "view_type": str(instance.get("view_type") or ""),
        "center": list(instance.get("center") or []),
        "bbox": list(instance.get("bbox") or []),
        "cluster_id": str(instance.get("cluster_id") or ""),
        "block_name_hint": {
            "value": None,
            "strength": "weak",
        },
        "evidence_refs": refs,
        "recognition_basis": {
            "method": method,
            "layer_as_hard_gate": False,
            "name_as_identity": False,
            "nearest_text": False,
        },
    }


def _attrib_view_ok(rules: Any, view_type: str) -> bool:
    checker = getattr(rules, "is_attrib_view_type", None)
    if checker is not None:
        return bool(checker(view_type))
    return bool(rules.is_plan_view_type(view_type))


def _symbol_scale_ok(
    rules: Any,
    instance: Mapping[str, Any],
    definitions: Mapping[str, Mapping[str, Any]] | None,
) -> bool:
    extent = getattr(rules, "is_device_symbol_extent", None)
    if extent is not None and not extent(instance.get("bbox")):
        return False
    if not definitions:
        return True
    record = definitions.get(str(instance.get("definition_ref") or ""))
    if record is None:
        return True
    definition_ok = getattr(rules, "is_device_symbol_definition", None)
    if definition_ok is not None:
        return bool(definition_ok(record))
    composition_ok = getattr(rules, "is_device_symbol_composition", None)
    if composition_ok is None:
        return True
    return bool(composition_ok(record.get("composition")))


def _semantic_of(rules: Any, identity: Mapping[str, str]) -> str | None:
    fn = getattr(rules, "semantic_kind", None)
    if fn is None:
        return None
    return str(fn(identity) or "") or None


def attrib_direct_observations(
    instances: Sequence[Mapping[str, Any]],
    rules: Any,
    *,
    furniture: frozenset[str] | set[str],
    definitions: Mapping[str, Mapping[str, Any]] | None = None,
    revision: str = "",
) -> tuple[list[dict[str, Any]], set[str]]:
    """路一：平面/系统图自由实例的属性直读。回 (观察, 已裁决实例键集)。"""

    observations: list[dict[str, Any]] = []
    resolved_keys: set[str] = set()
    rule_id = str(getattr(rules, "RULE_ID", "device_blocks"))
    for index, instance in enumerate(instances):
        if instance.get("nested"):
            continue
        if str(instance.get("cluster_id") or "") in furniture:
            continue
        if not _attrib_view_ok(rules, str(instance.get("view_type") or "")):
            continue
        if not _symbol_scale_ok(rules, instance, definitions):
            continue
        hit = best_attrib_identity(instance, rules)
        if hit is None:
            continue
        identity, attrib = hit
        extra = [
            ref
            for ref in (attrib.get("source_record_id"), attrib.get("occurrence_id"))
            if ref
        ]
        observations.append(
            _instance_observation(
                instance,
                identity=identity,
                method=METHOD_ATTRIB,
                rule_id=rule_id,
                extra_refs=extra,
                index=index,
                definitions=definitions,
                revision=revision,
                semantic=_semantic_of(rules, identity),
                instances=instances,
                rules=rules,
            )
        )
        resolved_keys.add(_instance_key(instance))
    return observations, resolved_keys


# ---------------------------------------------------------------------------
# 路二：图例座与配对（簇键版）。座 / 唯一样品 / 冲突弃权的纪律与
# observations.block_identity 一致；依赖方向不许 spatial→observations，
# 故此处独立实现并按簇（而非块名）配对，匿名块归并后同样适用。
# ---------------------------------------------------------------------------


def is_legend_title(value: str) -> bool:
    compact = str(value or "").replace(" ", "")
    return "图例" in compact and len(compact) <= _LEGEND_TITLE_MAX_LEN


def legend_seats_from_titles(
    texts: Sequence[Mapping[str, Any]],
) -> list[tuple[float, float, float, float]]:
    """「图例」标题展开成样品座。不是就近文字搜索窗。"""

    seats: list[tuple[float, float, float, float]] = []
    for text in texts:
        if not is_legend_title(str(text.get("value") or "")):
            continue
        box = bbox4(text.get("bbox"))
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


def _point_in_box(point: Sequence[float], box: Sequence[float]) -> bool:
    return (
        float(box[0]) <= float(point[0]) <= float(box[2])
        and float(box[1]) <= float(point[1]) <= float(box[3])
    )


def _in_any_seat(
    point: Sequence[float] | None, seats: Sequence[Sequence[float]]
) -> bool:
    if point is None:
        return False
    return any(_point_in_box(point, seat) for seat in seats)


def _sample_beside_label(
    center: Sequence[float], box: Sequence[float]
) -> bool:
    """样品在命名文字旁（同排横带内、不压字上）。"""

    x, y = float(center[0]), float(center[1])
    min_x, min_y, max_x, max_y = (float(v) for v in box)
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


def pair_legend_naming(
    texts: Sequence[Mapping[str, Any]],
    samples: Sequence[Mapping[str, Any]],
    seats: Sequence[Sequence[float]],
    naming_predicate: Callable[[str], bool],
) -> dict[str, dict[str, Any]]:
    """座内：命名文字 → 唯一样品 → 该簇的身份假设。

    0 或 2+ 个样品都不绑（不就近回退）；同簇两说不合即弃权。
    """

    if not seats:
        return {}
    seat_texts = [
        text
        for text in texts
        if naming_predicate(str(text.get("value") or ""))
        and not is_legend_title(str(text.get("value") or ""))
        and _in_any_seat(text.get("center"), seats)
    ]
    seat_samples = [
        sample
        for sample in samples
        if sample.get("center") is not None
        and _in_any_seat(sample.get("center"), seats)
    ]
    if not seat_texts or not seat_samples:
        return {}
    paired: dict[str, dict[str, Any]] = {}
    conflicts: set[str] = set()
    for text in seat_texts:
        box = bbox4(text.get("bbox"))
        if box is None:
            continue
        hits = [
            sample
            for sample in seat_samples
            if _sample_beside_label(sample["center"], box)
        ]
        if len(hits) != 1:
            continue
        cluster = str(hits[0].get("cluster_id") or "")
        if not cluster or cluster in conflicts:
            continue
        value = str(text.get("value") or "").strip()
        refs = [
            str(ref)
            for ref in (
                text.get("source_record_id"),
                hits[0].get("source_record_id"),
                hits[0].get("occurrence_id"),
            )
            if ref
        ]
        current = paired.get(cluster)
        if current is None:
            paired[cluster] = {
                "identity_text": value,
                "evidence_refs": refs,
                "basis": "legend_sample_named",
            }
        elif current["identity_text"] != value:
            conflicts.add(cluster)
            paired.pop(cluster, None)
    return paired


def merge_cluster_hypotheses(
    per_sheet: Sequence[Mapping[str, Mapping[str, Any]]],
) -> dict[str, dict[str, Any]]:
    """跨页合并假设：同簇两说不合即弃权，证据引用并集。"""

    merged: dict[str, dict[str, Any]] = {}
    conflicts: set[str] = set()
    for table in per_sheet:
        for cluster, hypothesis in table.items():
            if cluster in conflicts:
                continue
            current = merged.get(cluster)
            if current is None:
                merged[cluster] = dict(hypothesis)
                continue
            if current.get("identity_text") != hypothesis.get("identity_text"):
                conflicts.add(cluster)
                merged.pop(cluster, None)
                continue
            refs = list(current.get("evidence_refs") or [])
            for ref in hypothesis.get("evidence_refs") or []:
                if ref not in refs:
                    refs.append(ref)
            current["evidence_refs"] = refs
    return merged


def legend_hypotheses_for_sheet(
    context: Mapping[str, Any],
    texts: Sequence[Mapping[str, Any]],
    sheet_instances: Sequence[Mapping[str, Any]],
    rules: Any,
) -> dict[str, dict[str, Any]]:
    """路二第一步：一张图例候选页上的簇身份假设。

    两个来源，都只在图例候选页生效：座内命名文字旁的唯一样品；
    样品自带的身份属性（页角样品命名的属性形态）。
    """

    samples = [
        item
        for item in sheet_instances
        if not item.get("nested") and item.get("center") is not None
    ]
    seats = legend_seats_from_titles(texts)
    naming_predicate = getattr(rules, "is_legend_naming_text", None)
    hypotheses: dict[str, dict[str, Any]] = {}
    if naming_predicate is not None:
        hypotheses = pair_legend_naming(texts, samples, seats, naming_predicate)

    for item in samples:
        hit = best_attrib_identity(item, rules)
        if hit is None:
            continue
        identity, attrib = hit
        cluster = str(item.get("cluster_id") or "")
        refs = [
            str(ref)
            for ref in (
                item.get("source_record_id"),
                item.get("occurrence_id"),
                attrib.get("source_record_id"),
                attrib.get("occurrence_id"),
            )
            if ref
        ]
        candidate = {
            "identity_text": identity["value"],
            "identity_kind": identity["kind"],
            "evidence_refs": refs,
            "basis": "legend_sample_attrib",
        }
        current = hypotheses.get(cluster)
        if current is None:
            hypotheses[cluster] = candidate
        elif current.get("identity_text") != candidate["identity_text"]:
            # 同簇两说不合，弃权，不猜。
            hypotheses.pop(cluster, None)
    return hypotheses


def legend_pairing_observations(
    instances: Sequence[Mapping[str, Any]],
    contexts: Sequence[Mapping[str, Any]],
    texts_by_drawing: Mapping[str, Sequence[Mapping[str, Any]]],
    rules: Any,
    *,
    furniture: frozenset[str] | set[str],
    already_resolved: set[str],
    definitions: Mapping[str, Mapping[str, Any]] | None = None,
    revision: str = "",
) -> tuple[list[dict[str, Any]], set[str], dict[str, dict[str, Any]]]:
    """路二：图例假设 + 平面重复确认。回 (观察, 实例键, 簇身份表)。"""

    by_drawing: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in instances:
        by_drawing[str(item.get("drawing_number") or "")].append(item)

    per_sheet: list[dict[str, dict[str, Any]]] = []
    for context in contexts:
        if not rules.is_legend_view_type(str(context.get("view_type") or "")):
            continue
        drawing = str(context.get("drawing_number") or "")
        per_sheet.append(
            legend_hypotheses_for_sheet(
                context,
                texts_by_drawing.get(drawing, ()),
                by_drawing.get(drawing, ()),
                rules,
            )
        )
    hypotheses = merge_cluster_hypotheses(per_sheet)

    plan_instances_by_cluster: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in instances:
        if item.get("nested"):
            continue
        cluster = str(item.get("cluster_id") or "")
        if cluster in furniture:
            continue
        if rules.is_plan_view_type(str(item.get("view_type") or "")):
            plan_instances_by_cluster[cluster].append(item)

    min_repeat = _min_plan_repeat(rules)
    cluster_identities: dict[str, dict[str, Any]] = {}
    observations: list[dict[str, Any]] = []
    resolved_keys: set[str] = set()
    for cluster, hypothesis in hypotheses.items():
        plan_items = plan_instances_by_cluster.get(cluster, [])
        status = (
            STATUS_RESOLVED if len(plan_items) >= min_repeat else STATUS_HYPOTHESIS
        )
        cluster_identities[cluster] = {
            "identity_text": hypothesis.get("identity_text"),
            "identity_basis": hypothesis.get("basis"),
            "status": status,
            "plan_repeat": len(plan_items),
            "evidence_refs": list(hypothesis.get("evidence_refs") or []),
        }
        if status != STATUS_RESOLVED:
            continue
        identity = {
            "value": str(hypothesis.get("identity_text") or ""),
            "kind": str(hypothesis.get("identity_kind") or "legend_name"),
            "basis": str(hypothesis.get("basis") or "legend_sample_named"),
        }
        for index, item in enumerate(plan_items):
            key = _instance_key(item)
            if key in already_resolved or key in resolved_keys:
                continue
            observations.append(
                _instance_observation(
                    item,
                    identity=identity,
                    method=METHOD_LEGEND,
                    rule_id=str(getattr(rules, "RULE_ID", "device_blocks")),
                    extra_refs=list(hypothesis.get("evidence_refs") or []),
                    index=index,
                    definitions=definitions,
                    revision=revision,
                    semantic=_semantic_of(rules, identity),
                    instances=instances,
                    rules=rules,
                )
            )
            resolved_keys.add(key)
    return observations, resolved_keys, cluster_identities


def detect_array_support(
    instances: Sequence[Mapping[str, Any]],
    rules: Any,
) -> dict[str, int]:
    """路三：同簇同页 ≥3 个自由实例近共线且等距 → 阵列佐证（只加分）。"""

    groups: dict[tuple[str, str], list[tuple[float, float]]] = defaultdict(list)
    for item in instances:
        if item.get("nested") or item.get("center") is None:
            continue
        if not rules.is_plan_view_type(str(item.get("view_type") or "")):
            continue
        groups[
            (str(item.get("cluster_id") or ""), str(item.get("drawing_number") or ""))
        ].append((float(item["center"][0]), float(item["center"][1])))

    support: dict[str, int] = defaultdict(int)
    for (cluster, _drawing), points in groups.items():
        if _has_array_run(points):
            support[cluster] += 1
    return dict(support)


def _has_array_run(points: Sequence[tuple[float, float]]) -> bool:
    if len(points) < ARRAY_MIN_COUNT:
        return False
    for axis in (0, 1):
        ordered = sorted(points, key=lambda point: point[axis])
        span = ordered[-1][axis] - ordered[0][axis]
        if span <= 0.0:
            continue
        cross = [point[1 - axis] for point in ordered]
        if max(cross) - min(cross) > ARRAY_LINE_TOLERANCE * span + 1.0:
            continue
        deltas = [
            ordered[i + 1][axis] - ordered[i][axis] for i in range(len(ordered) - 1)
        ]
        median = sorted(deltas)[len(deltas) // 2]
        if median <= 0.0:
            continue
        if all(
            abs(delta - median) <= ARRAY_SPACING_TOLERANCE * median
            for delta in deltas
        ):
            return True
    return False


def plan_isomorph_observations(
    instances: Sequence[Mapping[str, Any]],
    rules: Any,
    *,
    furniture: frozenset[str] | set[str],
    already_resolved: set[str],
    seed_observations: Sequence[Mapping[str, Any]],
    definitions: Mapping[str, Mapping[str, Any]] | None = None,
    revision: str = "",
) -> tuple[list[dict[str, Any]], set[str]]:
    """同簇平面 ≥MIN_PLAN_REPEAT：已有 ATTRIB/图例身份的，未写属性的自由实例同构确认。"""

    by_cluster: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for observation in seed_observations:
        cluster = str(observation.get("cluster_id") or "")
        identity = observation.get("identity") or {}
        if cluster and identity.get("value"):
            by_cluster[cluster].append(identity)
    unique: dict[str, Mapping[str, str]] = {}
    for cluster, identities in by_cluster.items():
        values = {str(item.get("value") or "") for item in identities}
        if len(values) != 1:
            continue
        unique[cluster] = identities[0]

    plan_by_cluster: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in instances:
        if item.get("nested"):
            continue
        cluster = str(item.get("cluster_id") or "")
        if cluster in furniture or not rules.is_plan_view_type(
            str(item.get("view_type") or "")
        ):
            continue
        plan_by_cluster[cluster].append(item)

    min_repeat = _min_plan_repeat(rules)
    rule_id = str(getattr(rules, "RULE_ID", "device_blocks"))
    observations: list[dict[str, Any]] = []
    resolved_keys: set[str] = set()
    for cluster, identity in unique.items():
        plan_items = plan_by_cluster.get(cluster, [])
        if len(plan_items) < min_repeat:
            continue
        for index, item in enumerate(plan_items):
            key = _instance_key(item)
            if key in already_resolved or key in resolved_keys:
                continue
            if not _symbol_scale_ok(rules, item, definitions):
                continue
            observations.append(
                _instance_observation(
                    item,
                    identity=identity,
                    method=METHOD_ISOMORPH,
                    rule_id=rule_id,
                    index=index,
                    definitions=definitions,
                    revision=revision,
                    semantic=_semantic_of(rules, identity),
                    instances=instances,
                    rules=rules,
                )
            )
            resolved_keys.add(key)
    return observations, resolved_keys


def legend_sample_observations(
    instances: Sequence[Mapping[str, Any]],
    rules: Any,
    *,
    furniture: frozenset[str] | set[str],
    already_resolved: set[str],
    definitions: Mapping[str, Mapping[str, Any]] | None = None,
    revision: str = "",
) -> tuple[list[dict[str, Any]], set[str]]:
    """图例页样品自身的 ATTRIB 命名。不是平面设备，但是页角样品身份。"""

    observations: list[dict[str, Any]] = []
    resolved_keys: set[str] = set()
    rule_id = str(getattr(rules, "RULE_ID", "device_blocks"))
    for index, instance in enumerate(instances):
        if instance.get("nested"):
            continue
        key = _instance_key(instance)
        if key in already_resolved:
            continue
        if str(instance.get("cluster_id") or "") in furniture:
            continue
        if not rules.is_legend_view_type(str(instance.get("view_type") or "")):
            continue
        if not _symbol_scale_ok(rules, instance, definitions):
            continue
        hit = best_attrib_identity(instance, rules)
        if hit is None:
            continue
        identity, attrib = hit
        extra = [
            ref
            for ref in (attrib.get("source_record_id"), attrib.get("occurrence_id"))
            if ref
        ]
        observations.append(
            _instance_observation(
                instance,
                identity=identity,
                method=METHOD_LEGEND_SAMPLE,
                rule_id=rule_id,
                extra_refs=extra,
                index=index,
                definitions=definitions,
                revision=revision,
                semantic=_semantic_of(rules, identity),
                instances=instances,
                rules=rules,
            )
        )
        resolved_keys.add(key)
    return observations, resolved_keys


def geometry_isomorph_observations(
    instances: Sequence[Mapping[str, Any]],
    definitions: Mapping[str, Mapping[str, Any]],
    clusters: Mapping[str, str],
    rules: Any,
    *,
    furniture: frozenset[str] | set[str],
    already_resolved: set[str],
    seed_observations: Sequence[Mapping[str, Any]],
    revision: str = "",
) -> tuple[list[dict[str, Any]], set[str]]:
    """平面同构：几何签名只对应一种已命名身份时，跨有名块归并。两说不合弃权。"""

    sig_of_cluster: dict[str, tuple[tuple[str, str], ...]] = {}
    for source_id, cluster in clusters.items():
        record = definitions.get(source_id)
        if record is None:
            continue
        signature = tuple(record.get("geometry_signature") or ())
        if not signature or any(not part[1] for part in signature):
            continue
        current = sig_of_cluster.get(cluster)
        if current is None:
            sig_of_cluster[cluster] = signature
        elif current != signature:
            sig_of_cluster.pop(cluster, None)

    identity_of_cluster: dict[str, Mapping[str, str]] = {}
    conflicts: set[str] = set()
    for observation in seed_observations:
        cluster = str(observation.get("cluster_id") or "")
        identity = observation.get("identity") or {}
        value = str(identity.get("value") or "")
        if not cluster or not value:
            continue
        current = identity_of_cluster.get(cluster)
        if current is None:
            identity_of_cluster[cluster] = identity
        elif str(current.get("value") or "") != value:
            conflicts.add(cluster)
            identity_of_cluster.pop(cluster, None)

    by_signature: dict[tuple[tuple[str, str], ...], list[str]] = defaultdict(list)
    for cluster, signature in sig_of_cluster.items():
        by_signature[signature].append(cluster)

    unique_sig_identity: dict[tuple[tuple[str, str], ...], Mapping[str, str]] = {}
    for signature, cluster_ids in by_signature.items():
        texts = []
        chosen = None
        for cluster in cluster_ids:
            if cluster in conflicts:
                texts = []
                chosen = None
                break
            identity = identity_of_cluster.get(cluster)
            if identity is None:
                continue
            value = str(identity.get("value") or "")
            if value not in texts:
                texts.append(value)
                chosen = identity
        if len(texts) == 1 and chosen is not None:
            unique_sig_identity[signature] = chosen

    plan_by_cluster: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in instances:
        if item.get("nested"):
            continue
        cluster = str(item.get("cluster_id") or "")
        if cluster in furniture or not rules.is_plan_view_type(
            str(item.get("view_type") or "")
        ):
            continue
        plan_by_cluster[cluster].append(item)

    min_repeat = _min_plan_repeat(rules)
    rule_id = str(getattr(rules, "RULE_ID", "device_blocks"))
    observations: list[dict[str, Any]] = []
    resolved_keys: set[str] = set()
    for signature, identity in unique_sig_identity.items():
        plan_items: list[Mapping[str, Any]] = []
        for cluster in by_signature.get(signature, ()):
            plan_items.extend(plan_by_cluster.get(cluster, ()))
        if len(plan_items) < min_repeat:
            continue
        for index, item in enumerate(plan_items):
            key = _instance_key(item)
            if key in already_resolved or key in resolved_keys:
                continue
            observations.append(
                _instance_observation(
                    item,
                    identity=identity,
                    method=METHOD_ISOMORPH,
                    rule_id=rule_id,
                    index=index,
                    definitions=definitions,
                    revision=revision,
                    semantic=_semantic_of(rules, identity),
                    instances=instances,
                    rules=rules,
                )
            )
            resolved_keys.add(key)
    return observations, resolved_keys


def adjudicate_instances(
    instances: Sequence[Mapping[str, Any]],
    *,
    furniture: frozenset[str] | set[str],
    resolved_keys: set[str],
    rules: Any | None,
) -> list[dict[str, Any]]:
    """逐实例裁决：每个 INSERT 实例必须有下场，不静默丢弃。

    裁决表不是观察，不写 citation 形态引用（handle / cad:）。
    """

    verdicts: list[dict[str, Any]] = []
    for item in instances:
        key = _instance_key(item)
        if item.get("nested"):
            verdict, reason = VERDICT_COMPONENT, "nested_in_definition"
        elif str(item.get("cluster_id") or "") in furniture:
            verdict, reason = VERDICT_FURNITURE, "frame_locked_repetition"
        elif key in resolved_keys:
            verdict, reason = VERDICT_RESOLVED, ""
        elif rules is not None and rules.is_legend_view_type(
            str(item.get("view_type") or "")
        ):
            verdict, reason = VERDICT_LEGEND_SAMPLE, "on_legend_candidate_sheet"
        elif not item.get("drawing_number"):
            verdict, reason = VERDICT_UNRESOLVED, "outside_any_sheet"
        else:
            verdict, reason = VERDICT_UNRESOLVED, "no_identity_evidence"
        verdicts.append(
            {
                "instance": (
                    f"path:{item.get('occurrence_path')}"
                    if item.get("occurrence_path")
                    else f"entity:{item.get('handle')}"
                ),
                "insert_handle": item.get("handle"),
                "definition_id": _public_id(item.get("definition_ref")),
                "cluster_id": _public_id(item.get("cluster_id")),
                "drawing_number": item.get("drawing_number"),
                "view_type": item.get("view_type"),
                "verdict": verdict,
                "reason": reason,
            }
        )
    return verdicts


def run_project_device_block_extraction(
    *,
    documents_dir: str | Path,
    cad_ir_root: str | Path,
    output_dir: str | Path,
    facts_root: str | Path | None = None,
    disciplines: Sequence[str] | None = None,
    allow_frozen: bool = False,
) -> dict[str, Any]:
    """入口，签名对齐 ``run_project_annotation_extraction``。

    产物：``census.jsonl``（普查 + 身份状态）、``observations.jsonl``
    （设备观察）、``verdicts.jsonl``（逐实例裁决）、``manifest.json``。
    机电冻住时只出普查，不跑电气身份；单测可 ``allow_frozen=True``。
    """

    from cdm_ir.disciplines.registry import is_frozen_discipline
    from cdm_ir.spatial.annotation_extractor import project_disciplines_for

    documents_path = Path(documents_dir).expanduser().resolve()
    cad_ir_path = Path(cad_ir_root).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)

    revision = revision_key(facts_root, documents_path, cad_ir_path)
    contexts = load_sheet_contexts(documents_path)
    facts = load_cad_facts(cad_ir_path)
    census = build_project_block_census(facts, contexts, revision=revision)
    instances = census["instances"]
    furniture = census["furniture"]

    scope = (
        tuple(disciplines)
        if disciplines is not None
        else project_disciplines_for(documents_path)
    )
    if not allow_frozen:
        scope = tuple(key for key in scope if not is_frozen_discipline(key))
    rules = None
    active_discipline = None
    for key in scope:
        rules = device_rules_for_discipline(key)
        if rules is not None:
            active_discipline = key
            break

    observations: list[dict[str, Any]] = []
    resolved_keys: set[str] = set()
    cluster_identities: dict[str, dict[str, Any]] = {}
    array_support: dict[str, int] = {}
    if rules is not None:
        attrib_observations, attrib_keys = attrib_direct_observations(
            instances,
            rules,
            furniture=furniture,
            definitions=census["definitions"],
            revision=revision,
        )
        texts_by_drawing = {
            str(context.get("drawing_number") or ""): collect_view_text_items(
                context, facts.objects, facts.occurrences_by_object, revision
            )
            for context in contexts
            if rules.is_legend_view_type(str(context.get("view_type") or ""))
        }
        legend_observations, legend_keys, cluster_identities = (
            legend_pairing_observations(
                instances,
                contexts,
                texts_by_drawing,
                rules,
                furniture=furniture,
                already_resolved=attrib_keys,
                definitions=census["definitions"],
                revision=revision,
            )
        )
        seed = attrib_observations + legend_observations
        resolved_so_far = attrib_keys | legend_keys
        sample_observations, sample_keys = legend_sample_observations(
            instances,
            rules,
            furniture=furniture,
            already_resolved=resolved_so_far,
            definitions=census["definitions"],
            revision=revision,
        )
        resolved_so_far |= sample_keys
        isomorph_observations, isomorph_keys = plan_isomorph_observations(
            instances,
            rules,
            furniture=furniture,
            already_resolved=resolved_so_far,
            seed_observations=seed,
            definitions=census["definitions"],
            revision=revision,
        )
        resolved_so_far |= isomorph_keys
        geometry_observations, geometry_keys = geometry_isomorph_observations(
            instances,
            census["definitions"],
            census["clusters"],
            rules,
            furniture=furniture,
            already_resolved=resolved_so_far,
            seed_observations=seed + sample_observations,
            revision=revision,
        )
        array_support = detect_array_support(instances, rules)
        observations = (
            attrib_observations
            + legend_observations
            + sample_observations
            + isomorph_observations
            + geometry_observations
        )
        resolved_keys = resolved_so_far | geometry_keys

    definitions = census["definitions"]
    clusters = census["clusters"]
    for observation in observations:
        cluster = str(observation.get("cluster_id") or "")
        names = sorted(
            {
                str(record.get("name") or "")
                for source_id, record in definitions.items()
                if clusters.get(source_id) == cluster
            }
        )
        observation["block_name_hint"] = {
            "value": names[0] if len(names) == 1 else names,
            "strength": "weak",
        }
        if array_support.get(cluster):
            observation["array_support"] = True

    verdicts = adjudicate_instances(
        instances,
        furniture=furniture,
        resolved_keys=resolved_keys,
        rules=rules,
    )
    verdict_counts: dict[str, int] = defaultdict(int)
    for item in verdicts:
        verdict_counts[str(item["verdict"])] += 1

    resolved_by_cluster: dict[str, set[str]] = defaultdict(set)
    observed_values: dict[str, list[str]] = defaultdict(list)
    for observation in observations:
        cluster = str(observation.get("cluster_id") or "")
        resolved_by_cluster[cluster].add(str(observation.get("method")))
        value = str((observation.get("identity") or {}).get("value") or "")
        if value and value not in observed_values[cluster]:
            observed_values[cluster].append(value)

    rows = []
    for row in census["rows"]:
        cluster = str(row.get("cluster_id") or "")
        enriched = dict(row)
        enriched["definition_id"] = _public_id(enriched.pop("definition_ref", ""))
        enriched["cluster_id"] = _public_id(cluster)
        identity = cluster_identities.get(cluster)
        methods = resolved_by_cluster.get(cluster, set())
        attrib_hit = METHOD_ATTRIB in methods
        isomorph_hit = METHOD_ISOMORPH in methods
        sample_hit = METHOD_LEGEND_SAMPLE in methods
        legend_status = identity["status"] if identity is not None else None
        if identity is not None:
            enriched["legend_identity"] = {
                "status": legend_status,
                "text": identity.get("identity_text"),
                "basis": identity.get("identity_basis"),
                "plan_repeat": identity.get("plan_repeat"),
            }
        if cluster in furniture:
            enriched["identity_status"] = VERDICT_FURNITURE
            enriched["identity_text"] = None
        elif attrib_hit or legend_status == STATUS_RESOLVED or isomorph_hit or sample_hit:
            enriched["identity_status"] = STATUS_RESOLVED
            values = observed_values.get(cluster, [])
            enriched["identity_text"] = (
                identity.get("identity_text")
                if identity and identity.get("identity_text")
                else (values[0] if len(values) == 1 else values or None)
            )
            enriched["identity_methods"] = [
                method
                for method, hit in (
                    (METHOD_ATTRIB, attrib_hit),
                    (METHOD_LEGEND, legend_status == STATUS_RESOLVED),
                    (METHOD_ISOMORPH, isomorph_hit),
                    (METHOD_LEGEND_SAMPLE, sample_hit),
                )
                if hit
            ]
        elif legend_status == STATUS_HYPOTHESIS:
            enriched["identity_status"] = STATUS_HYPOTHESIS
            enriched["identity_text"] = identity.get("identity_text")
        else:
            enriched["identity_status"] = STATUS_UNRESOLVED
            enriched["identity_text"] = None
        enriched["array_support_sheets"] = int(array_support.get(cluster, 0))
        rows.append(enriched)

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": PACKAGE_KIND,
        "revision_key": revision,
        "discipline": active_discipline,
        "rule_id": str(getattr(rules, "RULE_ID", "")) if rules else None,
        "anonymous_merge_route": census["anonymous_merge_route"],
        "summary": {
            "sheet_context_count": len(contexts),
            "definition_count": len(rows),
            "insert_entity_count": len(
                {str(item.get("insert_source_id")) for item in instances}
            ),
            "instance_count": len(instances),
            "verdicts": dict(sorted(verdict_counts.items())),
            "decided_fraction": (
                (len(verdicts) - verdict_counts.get(VERDICT_UNRESOLVED, 0))
                / len(verdicts)
                if verdicts
                else 0.0
            ),
            "observation_count": len(observations),
            "attrib_direct_count": sum(
                1 for item in observations if item.get("method") == METHOD_ATTRIB
            ),
            "legend_pairing_count": sum(
                1 for item in observations if item.get("method") == METHOD_LEGEND
            ),
            "plan_isomorph_count": sum(
                1 for item in observations if item.get("method") == METHOD_ISOMORPH
            ),
            "legend_sample_count": sum(
                1 for item in observations if item.get("method") == METHOD_LEGEND_SAMPLE
            ),
            "legend_resolved_clusters": sorted(
                _public_id(cluster)
                for cluster, identity in cluster_identities.items()
                if identity.get("status") == STATUS_RESOLVED
            ),
            "legend_hypothesis_clusters": sorted(
                _public_id(cluster)
                for cluster, identity in cluster_identities.items()
                if identity.get("status") == STATUS_HYPOTHESIS
            ),
            "furniture_cluster_count": len(furniture),
            "array_support_cluster_count": len(array_support),
        },
        "in_default_pipeline": False,
    }
    for observation in observations:
        observation["cluster_id"] = _public_id(observation.get("cluster_id"))
    write_jsonl(destination / "census.jsonl", rows)
    write_jsonl(destination / "observations.jsonl", observations)
    write_jsonl(destination / "verdicts.jsonl", verdicts)
    write_json(destination / "manifest.json", manifest)
    return manifest
