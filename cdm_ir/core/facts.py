"""CAD-IR 事实包的一次性加载。

每个单元各自全量读 objects/occurrences/geometries/transforms 的样板
收敛到这里；索引口径（objects_by_ref、occurrences_by_object）只此一份。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .io import read_jsonl


@dataclass(frozen=True)
class CadFacts:
    objects: list[dict[str, Any]]
    occurrences: list[dict[str, Any]]
    geometries: dict[str, dict[str, Any]]
    transforms: dict[str, Any]
    objects_by_ref: dict[str, dict[str, Any]] = field(default_factory=dict)
    occurrences_by_object: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


def load_cad_facts(cad_ir_root: str | Path) -> CadFacts:
    root = Path(cad_ir_root).expanduser().resolve()
    objects = read_jsonl(root / "objects.jsonl")
    occurrences = read_jsonl(root / "occurrences.jsonl")
    geometries = {
        str(item["geometry_id"]): item
        for item in read_jsonl(root / "geometries.jsonl")
        if item.get("geometry_id")
    }
    transforms = {
        str(item["transform_id"]): item.get("matrix")
        for item in read_jsonl(root / "transforms.jsonl")
        if item.get("transform_id")
    }
    objects_by_ref = {
        str(item["source_id"]): item for item in objects if item.get("source_id")
    }
    occurrences_by_object: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for occurrence in occurrences:
        occurrences_by_object[str(occurrence.get("object") or "")].append(occurrence)
    return CadFacts(
        objects=objects,
        occurrences=occurrences,
        geometries=geometries,
        transforms=transforms,
        objects_by_ref=objects_by_ref,
        occurrences_by_object=dict(occurrences_by_object),
    )
