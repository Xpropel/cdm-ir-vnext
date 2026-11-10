"""SolidView：3D 实体只读查询面（战役七 7-0 空壳）。

无 ``components/solid_objects/`` 时 open 返回空结果，不抛错。
不产实体、不挤网格、不改 L6/L7。
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Sequence

SCHEMA_ID = "cdm.solid_object/1.0.0"
SCHEMA_VERSION = "1.0.0"
SOLID_LAYER_KEY = "solid_objects"
SOLID_OBJECTS_REL = Path("components") / "solid_objects"

SOLID_TYPES = frozenset(
    {
        "wall_leaf",
        "column",
        "beam",
        "slab",
        "door_void",
        "window_void",
        "opening_void",
    }
)
Z_STATUSES = frozenset(
    {
        "evidenced",
        "derived_from_storey_map",
        "unresolved",
        "degraded",
    }
)
GEOMETRY_STATUSES = frozenset(
    {
        "complete",
        "parameterized",
        "recorded_plan",
        "skipped_legal",
        "skipped_missing",
    }
)
STOOD_UP = frozenset({"complete", "parameterized", "recorded_plan"})
SKIPPED_LEGAL = "skipped_legal"
COMPLETE_LIKE = frozenset({"complete", "parameterized"})
L5_KIND_TO_SOLID = MappingProxyType(
    {
        "wall_leaf": "wall_leaf",
        "column": "column",
        "beam": "beam",
        "slab": "slab",
        "door": "door_void",
        "window": "window_void",
        "opening": "opening_void",
    }
)

_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1] / "evidence" / "schemas" / "solid_object.schema.json"
)


def solid_object_schema() -> dict[str, Any]:
    return json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))


def validate_solid_object(row: Mapping[str, Any]) -> None:
    from jsonschema import Draft202012Validator

    Draft202012Validator(solid_object_schema()).validate(dict(row))


def is_zero_height(row: Mapping[str, Any]) -> bool:
    bottom = row.get("z_bottom")
    top = row.get("z_top")
    return isinstance(bottom, (int, float)) and isinstance(top, (int, float)) and bottom == top


def absolute_z_overlay(
    z_bottom: float | None,
    z_top: float | None,
    offset_m: float | None,
) -> dict[str, float | None] | None:
    """相对 z + 本盘 datum。offset 非 resolved 数则返回 None，不编造。"""

    if not isinstance(offset_m, (int, float)):
        return None
    bottom = None if not isinstance(z_bottom, (int, float)) else float(z_bottom) + float(offset_m)
    top = None if not isinstance(z_top, (int, float)) else float(z_top) + float(offset_m)
    if bottom is None and top is None:
        return None
    return {"bottom": bottom, "top": top}


class SolidObject(Mapping[str, Any]):
    """只读固体行。字段见 ``cdm.solid_object/1.0.0``。"""

    __slots__ = ("_data",)

    def __init__(self, data: Mapping[str, Any]) -> None:
        self._data = MappingProxyType(dict(data))

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __iter__(self):
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            return self._data[name]
        except KeyError as error:
            raise AttributeError(name) from error

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def as_dict(self) -> dict[str, Any]:
        return dict(self._data)


class SolidView:
    """按构件 / 类型 / 层查询固体。空盘不抛错。"""

    def __init__(
        self,
        project_root: Path,
        solids: Sequence[SolidObject] = (),
    ) -> None:
        self.project_root = Path(project_root)
        self.index_root = self.project_root / SOLID_OBJECTS_REL
        self._solids = tuple(solids)
        self._by_member: dict[str, list[SolidObject]] = defaultdict(list)
        self._by_type: dict[str, list[SolidObject]] = defaultdict(list)
        self._by_storey: dict[str, list[SolidObject]] = defaultdict(list)
        for solid in self._solids:
            member = str(solid.get("candidate_group_id") or "").strip()
            if member:
                self._by_member[member].append(solid)
            for extra in solid.get("candidate_group_ids") or ():
                token = str(extra or "").strip()
                if token:
                    self._by_member[token].append(solid)
            solid_type = str(solid.get("solid_type") or "")
            if solid_type:
                self._by_type[solid_type].append(solid)
            storey = str(solid.get("storey_ref") or "").strip()
            if storey:
                self._by_storey[storey].append(solid)

    @classmethod
    def open(cls, project_root: str | Path) -> SolidView:
        dest = Path(project_root).expanduser().resolve()
        folder = dest / SOLID_OBJECTS_REL
        if not folder.is_dir():
            return cls(dest, ())
        return cls(dest, tuple(_load_solids(folder)))

    def for_member(self, candidate_group_id: str) -> tuple[SolidObject, ...]:
        return tuple(self._by_member.get(str(candidate_group_id or ""), ()))

    def by_type(self, solid_type: str) -> tuple[SolidObject, ...]:
        return tuple(self._by_type.get(str(solid_type or ""), ()))

    def by_storey(self, storey_id: str) -> tuple[SolidObject, ...]:
        return tuple(self._by_storey.get(str(storey_id or "").strip(), ()))

    def unresolved_z(self) -> tuple[SolidObject, ...]:
        return tuple(
            solid
            for solid in self._solids
            if str(solid.get("z_status") or "") == "unresolved"
        )

    def conservation_summary(self) -> dict[str, Any]:
        """立起 + 合法跳过 vs L5 分母。无制品时只报骨架，不假装守恒已过。"""

        l5 = _l5_denominator(self.project_root)
        by_status = Counter(str(solid.get("geometry_status") or "") for solid in self._solids)
        stood_up = sum(by_status[status] for status in STOOD_UP)
        skipped_legal = by_status[SKIPPED_LEGAL]
        skipped_missing = by_status["skipped_missing"]
        accounted = stood_up + skipped_legal + skipped_missing
        artifact_present = self.index_root.is_dir()
        return {
            "artifact_present": artifact_present,
            "solid_count": len(self._solids),
            "stood_up": stood_up,
            "skipped_legal": skipped_legal,
            "skipped_missing": skipped_missing,
            "accounted": accounted,
            "l5_denominator": dict(l5),
            "l5_total": sum(l5.values()),
            "by_geometry_status": dict(by_status),
            "conservation_ok": (
                accounted == sum(l5.values()) if artifact_present else None
            ),
        }


def _l5_denominator(project_root: Path) -> Counter[str]:
    counts: Counter[str] = Counter()
    path = project_root / "spatial-observations" / "candidate_groups.jsonl"
    if not path.is_file():
        return counts
    try:
        handle = path.open(encoding="utf-8")
    except OSError:
        return counts
    with handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            try:
                row = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, Mapping):
                continue
            kind = str(row.get("candidate_kind") or "")
            if kind == "wall_leaf":
                if _wall_resolution_status(row) != "selected":
                    continue
                counts["wall_leaf"] += 1
                continue
            solid_type = L5_KIND_TO_SOLID.get(kind)
            if solid_type in {"column", "beam", "slab", "door_void", "window_void"}:
                counts[solid_type] += 1
    return counts


def _wall_resolution_status(row: Mapping[str, Any]) -> str:
    identity = row.get("identity") if isinstance(row.get("identity"), Mapping) else {}
    resolution = (
        identity.get("wall_resolution")
        if isinstance(identity.get("wall_resolution"), Mapping)
        else None
    )
    if not isinstance(resolution, Mapping):
        resolution = (
            row.get("wall_resolution")
            if isinstance(row.get("wall_resolution"), Mapping)
            else {}
        )
    return str((resolution or {}).get("status") or "")


def _load_solids(folder: Path) -> Iterable[SolidObject]:
    paths = [folder / "observations.jsonl", folder / "solids.jsonl"]
    paths.extend(
        path
        for path in sorted(folder.glob("*.jsonl"))
        if path.name not in {"observations.jsonl", "solids.jsonl", "plot_class.jsonl"}
    )
    seen: set[int] = set()
    for path in paths:
        if not path.is_file() or id(path) in seen:
            continue
        seen.add(id(path))
        yield from _iter_solid_file(path)


def _iter_solid_file(path: Path) -> Iterable[SolidObject]:
    try:
        handle = path.open(encoding="utf-8")
    except OSError:
        return
    with handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            try:
                row = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, Mapping):
                continue
            nested = row.get("solids")
            if isinstance(nested, list):
                for item in nested:
                    if isinstance(item, Mapping):
                        yield SolidObject(item)
                continue
            if str(row.get("schema_id") or "") == SCHEMA_ID or "solid_type" in row:
                yield SolidObject(row)
