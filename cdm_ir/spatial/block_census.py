"""块定义普查器（通用，跨专业）。

每定义一行：名称、匿名种类、实例数（实体级 / 出现级 / 自由 / 嵌套）、
内部实体构成、属性值普查、实例所在页与 view_type 分布、图框家具判定、
匿名块归并簇。

匿名动态块回溯路线：本 CAD-IR 的 XRECORD 只有壳（无载荷），
``AcDbDynamicBlockTrueName`` 与 BLOCKPROPERTIESTABLE 的关联都不可得；
故采用**内部几何签名聚类**归并同形匿名块——签名是子实体
(dxf, shape_signature_hash|geometry_exact_hash) 的多重集，只描述图形差，
不看图层名 / 块名 / 颜色。ATTDEF 的 tag 同样未进 CAD-IR，普查表以
实例 ATTRIB 值普查代替 tag 集，并如实标注 ``attdef_tags_available=False``。

身份不在这里裁决：普查器只出事实表，身份由
``spatial.device_block_extractor`` 按专业规则包坐实。
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from typing import Any, Mapping, Sequence

from cdm_ir.core.facts import CadFacts
from cdm_ir.evidence.block_census import (
    composition_from_entities,
    composition_signature,
)
from cdm_ir.primitives.view_collect import bbox4, source_record_id

SPACE_NAMES = frozenset({"*MODEL_SPACE", "*PAPER_SPACE"})

#: 图框家具判定：同簇自由实例在 ≥3 页、每页恰 1 个、相对页框位置几乎不动。
FURNITURE_MIN_SHEETS = 3
FURNITURE_REL_TOLERANCE = 0.02


def insert_definition_ref(entity: Mapping[str, Any]) -> str:
    """INSERT 指向块定义的引用。两代 CAD-IR 字段名并存，读边界收拢。"""

    return str(
        entity.get("block_definition_ref") or entity.get("definition_ref") or ""
    )


def attrib_owner_ref(entity: Mapping[str, Any]) -> str:
    return str(entity.get("attribute_owner_ref") or entity.get("owner_ref") or "")


def anonymous_kind(name: str) -> str | None:
    """匿名块种类只按 AutoCAD 命名语法认：*U 动态、*D 尺寸、其余 *X 等。"""

    text = str(name or "")
    if not text.startswith("*") or text in SPACE_NAMES:
        return None
    if text.startswith("*U"):
        return "dynamic"
    if text.startswith("*A"):
        return "annotative"
    if text.startswith("*D"):
        return "dimension"
    return "other"


def geometry_signature(
    entities: Sequence[Mapping[str, Any]],
) -> tuple[tuple[str, str], ...]:
    """内部几何签名：子实体 (dxf, 形状哈希) 多重集。只描述图形差。"""

    items = []
    for entity in entities:
        dxf = str(entity.get("dxf") or "").upper()
        if not dxf or dxf in {"BLOCK", "ENDBLK", "SEQEND"}:
            continue
        digest = str(
            entity.get("shape_signature_hash")
            or entity.get("geometry_exact_hash")
            or ""
        )
        items.append((dxf, digest))
    return tuple(sorted(items))


def index_definitions(facts: CadFacts) -> dict[str, dict[str, Any]]:
    """块定义索引：source_id → 定义记录（含内部实体、构成、签名）。"""

    entities_by_owner: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in facts.objects:
        if str(item.get("object_type") or "") == "entity" and item.get("owner_ref"):
            entities_by_owner[str(item["owner_ref"])].append(item)

    definitions: dict[str, dict[str, Any]] = {}
    for item in facts.objects:
        if str(item.get("object_type") or "") != "block":
            continue
        source_id = str(item.get("source_id") or "")
        if not source_id:
            continue
        name = str(item.get("name") or "")
        if name in SPACE_NAMES:
            continue
        entities = entities_by_owner.get(source_id, [])
        composition = composition_from_entities(entities)
        definitions[source_id] = {
            "definition_ref": source_id,
            "name": name,
            "handle": str(item.get("handle") or ""),
            "anonymous_kind": anonymous_kind(name),
            "entities": entities,
            "composition": composition,
            "composition_signature": list(composition_signature(composition)),
            "attdef_count": sum(
                1 for entity in entities if str(entity.get("dxf")) == "ATTDEF"
            ),
            "geometry_signature": geometry_signature(entities),
        }
    return definitions


def merge_anonymous_clusters(
    definitions: Mapping[str, Mapping[str, Any]],
) -> dict[str, str]:
    """匿名动态块按几何签名归并；有名块各自成簇（名字不参与归并）。"""

    clusters: dict[str, str] = {}
    for source_id, record in definitions.items():
        if record.get("anonymous_kind") == "dynamic":
            signature = record.get("geometry_signature") or ()
            digest = hashlib.sha1(repr(signature).encode("utf-8")).hexdigest()[:12]
            clusters[source_id] = f"anonymous-cluster:{digest}"
        else:
            clusters[source_id] = f"definition:{source_id}"
    return clusters


def _entity_nested(entity: Mapping[str, Any], facts: CadFacts) -> bool:
    owner = facts.objects_by_ref.get(str(entity.get("owner_ref") or ""))
    if owner is None:
        return False
    return (
        str(owner.get("object_type") or "") == "block"
        and str(owner.get("name") or "") not in SPACE_NAMES
    )


def _sheet_for_point(
    point: Sequence[float],
    contexts: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    for context in contexts:
        box = bbox4(context.get("bbox"))
        if box is None:
            continue
        if box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]:
            return context
    return None


def _attribs_by_parent_occurrence(
    facts: CadFacts,
    revision: str,
) -> dict[str, list[dict[str, Any]]]:
    """ATTRIB 出现按父（宿主 INSERT）出现路径归堆。"""

    result: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for entity in facts.objects:
        if str(entity.get("dxf") or "") != "ATTRIB":
            continue
        handle = str(entity.get("handle") or "")
        text = str(entity.get("text") or "").strip()
        for occurrence in facts.occurrences_by_object.get(
            str(entity.get("source_id") or ""), ()
        ):
            parent = str(occurrence.get("parent_occurrence") or "")
            if not parent.startswith("occurrence:"):
                path = str(occurrence.get("occurrence_path") or "")
                parent = "occurrence:" + path.rsplit("/", 1)[0] if "/" in path else ""
            if not parent:
                continue
            result[parent].append(
                {
                    "text": text,
                    "handle": handle,
                    "source_record_id": source_record_id(revision, handle),
                    "occurrence_id": (
                        f"occurrence:{occurrence.get('occurrence_path') or ''}"
                    ),
                    "invisible": bool(
                        (entity.get("attributes") or {}).get("invisible")
                    ),
                }
            )
    return dict(result)


def collect_block_instances(
    facts: CadFacts,
    contexts: Sequence[Mapping[str, Any]],
    *,
    clusters: Mapping[str, str],
    revision: str,
) -> list[dict[str, Any]]:
    """INSERT 实例表：每出现一行；无出现的 INSERT 也保一行（可裁决）。

    嵌套判定是拓扑事实：实体宿主是块定义、或出现路径深度 >2，
    都说明该实例是别的定义的零件，不是自由摆放。
    """

    attribs = _attribs_by_parent_occurrence(facts, revision)
    instances: list[dict[str, Any]] = []
    for entity in facts.objects:
        if str(entity.get("dxf") or "") != "INSERT":
            continue
        source_id = str(entity.get("source_id") or "")
        handle = str(entity.get("handle") or "")
        definition_ref = insert_definition_ref(entity)
        entity_nested = _entity_nested(entity, facts)
        base = {
            "insert_source_id": source_id,
            "handle": handle,
            "definition_ref": definition_ref,
            "cluster_id": clusters.get(definition_ref, f"definition:{definition_ref}"),
            "source_record_id": source_record_id(revision, handle),
        }
        occurrences = facts.occurrences_by_object.get(source_id, ())
        if not occurrences:
            instances.append(
                {
                    **base,
                    "occurrence_id": None,
                    "occurrence_path": None,
                    "nested": entity_nested,
                    "bbox": None,
                    "center": None,
                    "drawing_number": "",
                    "view_type": "",
                    "attribs": [],
                }
            )
            continue
        for occurrence in occurrences:
            path = str(occurrence.get("occurrence_path") or "")
            nested = entity_nested or len(path.split("/")) > 2
            box = bbox4(occurrence.get("bbox"))
            center = None
            drawing = ""
            view_type = ""
            if box is not None:
                center = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
                context = _sheet_for_point(center, contexts)
                if context is not None:
                    drawing = str(context.get("drawing_number") or "")
                    view_type = str(context.get("view_type") or "")
            occurrence_id = f"occurrence:{path}"
            instances.append(
                {
                    **base,
                    "occurrence_id": occurrence_id,
                    "occurrence_path": path,
                    "nested": nested,
                    "bbox": list(box) if box is not None else None,
                    "center": list(center) if center is not None else None,
                    "drawing_number": drawing,
                    "view_type": view_type,
                    "attribs": attribs.get(occurrence_id, []),
                }
            )
    return instances


def frame_furniture_clusters(
    instances: Sequence[Mapping[str, Any]],
    contexts: Sequence[Mapping[str, Any]],
    *,
    min_sheets: int = FURNITURE_MIN_SHEETS,
    rel_tolerance: float = FURNITURE_REL_TOLERANCE,
) -> set[str]:
    """图框家具：同簇自由实例 ≥min_sheets 页、每页恰一、页框相对位置锁死。

    这是几何 / 分布证据，不读块名。图签、院标、会签栏都会被它收走。
    """

    sheet_boxes = {
        str(context.get("drawing_number") or ""): bbox4(context.get("bbox"))
        for context in contexts
    }
    by_cluster: dict[str, dict[str, list[tuple[float, float]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for item in instances:
        if item.get("nested") or not item.get("drawing_number"):
            continue
        center = item.get("center")
        box = sheet_boxes.get(str(item.get("drawing_number")))
        if center is None or box is None:
            continue
        width = max(box[2] - box[0], 1.0)
        height = max(box[3] - box[1], 1.0)
        rel = ((center[0] - box[0]) / width, (center[1] - box[1]) / height)
        by_cluster[str(item.get("cluster_id"))][str(item.get("drawing_number"))].append(
            rel
        )

    furniture: set[str] = set()
    for cluster_id, sheets in by_cluster.items():
        if len(sheets) < min_sheets:
            continue
        if any(len(points) != 1 for points in sheets.values()):
            continue
        xs = [points[0][0] for points in sheets.values()]
        ys = [points[0][1] for points in sheets.values()]
        if max(xs) - min(xs) <= rel_tolerance and max(ys) - min(ys) <= rel_tolerance:
            furniture.add(cluster_id)
    return furniture


def build_census_rows(
    definitions: Mapping[str, Mapping[str, Any]],
    clusters: Mapping[str, str],
    instances: Sequence[Mapping[str, Any]],
    furniture: set[str] | frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """普查表：每定义一行。只写事实与簇归属，不写身份裁决。"""

    by_definition: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in instances:
        by_definition[str(item.get("definition_ref"))].append(item)

    cluster_sizes = Counter(clusters.values())
    rows: list[dict[str, Any]] = []
    for source_id, record in definitions.items():
        placed = by_definition.get(source_id, [])
        if not placed and not record.get("anonymous_kind"):
            # 未被 INSERT 的具名定义不进普查表（多是图库残留）。
            continue
        sheet_counts = Counter(
            str(item.get("drawing_number"))
            for item in placed
            if item.get("drawing_number")
        )
        view_type_counts = Counter(
            str(item.get("view_type")) for item in placed if item.get("view_type")
        )
        attrib_values = Counter(
            value
            for item in placed
            for value in (
                str(attrib.get("text") or "").strip()
                for attrib in item.get("attribs") or []
            )
            if value
        )
        cluster_id = clusters.get(source_id, f"definition:{source_id}")
        rows.append(
            {
                "definition_ref": source_id,
                "name": record.get("name"),
                "anonymous_kind": record.get("anonymous_kind"),
                "cluster_id": cluster_id,
                "cluster_size": int(cluster_sizes.get(cluster_id, 1)),
                "instance_count": len(placed),
                "free_count": sum(1 for item in placed if not item.get("nested")),
                "nested_count": sum(1 for item in placed if item.get("nested")),
                "composition": dict(record.get("composition") or {}),
                "composition_signature": list(
                    record.get("composition_signature") or []
                ),
                "attdef_count": int(record.get("attdef_count") or 0),
                "attdef_tags_available": False,
                "attrib_value_census": dict(attrib_values.most_common(12)),
                "sheets": dict(sheet_counts),
                "view_types": dict(view_type_counts),
                "frame_furniture": cluster_id in furniture,
            }
        )
    rows.sort(key=lambda row: (-int(row["instance_count"]), str(row["name"])))
    return rows


def build_project_block_census(
    facts: CadFacts,
    contexts: Sequence[Mapping[str, Any]],
    *,
    revision: str,
) -> dict[str, Any]:
    """一个项目的完整普查：定义、簇、实例、家具、表行。"""

    definitions = index_definitions(facts)
    clusters = merge_anonymous_clusters(definitions)
    instances = collect_block_instances(
        facts, contexts, clusters=clusters, revision=revision
    )
    furniture = frame_furniture_clusters(instances, contexts)
    rows = build_census_rows(definitions, clusters, instances, furniture)
    return {
        "definitions": definitions,
        "clusters": clusters,
        "instances": instances,
        "furniture": furniture,
        "rows": rows,
        "anonymous_merge_route": "geometry_signature_clustering",
    }
