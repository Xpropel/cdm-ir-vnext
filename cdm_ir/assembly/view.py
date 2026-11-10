"""AssemblyView：装配边只读查询面（战役六 6-0 空壳）。

无 ``components/assembly_index/`` 时 open 返回空结果，不抛错。
不产边、不就近补边、不改几何。
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Sequence

SCHEMA_ID = "cdm.assembly_edge/1.0.0"
SCHEMA_VERSION = "1.0.0"
ASSEMBLY_LAYER_KEY = "assembly_index"
ASSEMBLY_INDEX_REL = Path("components") / "assembly_index"

EDGE_TYPES = frozenset(
    {
        "indicator_path",
        "mark_to_member",
        "mark_to_outline",
        "bubble_to_axis",
        "circle_to_interior_text",
        "bubble_to_detail",
        "dimension_to_axis",
        "dimension_to_edge",
        "sheet_to_storey",
        "member_to_storey",
        "elevation_to_host",
        "opening_to_wall_host",
        "cross_page_same_mark",
        "kz_assign",
        "legend_sample_to_plan",
    }
)
BASIS_LEVELS = frozenset(
    {
        "object_end_unique",
        "object_end_approach",
        "companion_path",
        "centered_mark",
        "axis_extension_bubble",
        "interior_text",
        "prescribed_seat",
        "title_token",
        "plan_datum",
        "h_annotation",
        "column_ladder",
        "cut_in_wall_band",
        "adjudicated_closed_set",
        "score_window",
        "drawing_number_mark",
        "same_page_same_as",
        "section_title",
    }
)
FORBIDDEN_BASIS = frozenset({"nearest_text", "nearest_object", "layer_name", "color"})
EDGE_STATUSES = frozenset(
    {"bound", "deferred", "conflicting", "adjudicated", "unbound_legal"}
)
IDENTITY_KEYS = (
    "source_record_id",
    "occurrence_id",
    "candidate_group_id",
    "drawing_number",
    "storey_id",
)
UNRESOLVED_DEFAULT = ("deferred", "conflicting")

_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1] / "evidence" / "schemas" / "assembly_edge.schema.json"
)


def assembly_edge_schema() -> dict[str, Any]:
    return json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))


def validate_assembly_edge(row: Mapping[str, Any]) -> None:
    from jsonschema import Draft202012Validator

    Draft202012Validator(assembly_edge_schema()).validate(dict(row))


def endpoint_has_identity(endpoint: Mapping[str, Any] | None) -> bool:
    if not isinstance(endpoint, Mapping):
        return False
    return any(str(endpoint.get(key) or "").strip() for key in IDENTITY_KEYS)


class AssemblyEdge(Mapping[str, Any]):
    """只读装配边。字段见 ``cdm.assembly_edge/1.0.0``。"""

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

    @property
    def left(self) -> Mapping[str, Any]:
        payload = self._data.get("left")
        return payload if isinstance(payload, Mapping) else {}

    @property
    def right(self) -> Mapping[str, Any]:
        payload = self._data.get("right")
        return payload if isinstance(payload, Mapping) else {}


class AssemblyView:
    """按页/按类型查询装配边。空盘不抛错。"""

    def __init__(
        self,
        project_root: Path,
        edges: Sequence[AssemblyEdge] = (),
    ) -> None:
        self.project_root = Path(project_root)
        self.index_root = self.project_root / ASSEMBLY_INDEX_REL
        self._edges = tuple(edges)
        self._by_member: dict[str, list[AssemblyEdge]] = defaultdict(list)
        self._by_source: dict[str, list[AssemblyEdge]] = defaultdict(list)
        self._by_sheet: dict[str, list[AssemblyEdge]] = defaultdict(list)
        self._by_type: dict[str, list[AssemblyEdge]] = defaultdict(list)
        for edge in self._edges:
            for endpoint in (edge.left, edge.right):
                for key in ("candidate_group_id", "occurrence_id"):
                    token = str(endpoint.get(key) or "").strip()
                    if token:
                        self._by_member[token].append(edge)
                source = str(endpoint.get("source_record_id") or "").strip()
                if source:
                    self._by_source[source].append(edge)
                drawing = str(endpoint.get("drawing_number") or "").strip()
                if drawing:
                    self._by_sheet[drawing].append(edge)
            for drawing in edge.get("drawing_numbers") or ():
                token = str(drawing or "").strip()
                if token:
                    self._by_sheet[token].append(edge)
            edge_type = str(edge.get("edge_type") or "")
            if edge_type:
                self._by_type[edge_type].append(edge)

    @classmethod
    def open(cls, project_root: str | Path) -> AssemblyView:
        dest = Path(project_root).expanduser().resolve()
        folder = dest / ASSEMBLY_INDEX_REL
        if not folder.is_dir():
            return cls(dest, ())
        return cls(dest, tuple(_load_edges(folder)))

    def for_member(self, member_id: str) -> tuple[AssemblyEdge, ...]:
        return tuple(self._by_member.get(str(member_id or ""), ()))

    def for_source(self, source_record_id: str) -> tuple[AssemblyEdge, ...]:
        return tuple(self._by_source.get(str(source_record_id or ""), ()))

    def for_sheet(self, drawing_number: str) -> tuple[AssemblyEdge, ...]:
        return tuple(self._by_sheet.get(str(drawing_number or "").strip(), ()))

    def by_type(self, edge_type: str) -> tuple[AssemblyEdge, ...]:
        return tuple(self._by_type.get(str(edge_type or ""), ()))

    def unresolved(
        self,
        edge_type: str | None = None,
        status: Sequence[str] = UNRESOLVED_DEFAULT,
    ) -> tuple[AssemblyEdge, ...]:
        wanted_status = {str(item) for item in status}
        wanted_type = str(edge_type) if edge_type else ""
        found: list[AssemblyEdge] = []
        for edge in self._edges:
            if wanted_type and str(edge.get("edge_type") or "") != wanted_type:
                continue
            if str(edge.get("status") or "") not in wanted_status:
                continue
            found.append(edge)
        return tuple(found)

    def duals(self, edge_type: str) -> tuple[AssemblyEdge, ...]:
        """对偶缺失列表。``one_way`` / ``two_way`` / ``pending_dual`` 视为已声明，不要求第二条边。"""

        rows = self.by_type(edge_type)
        pairs = {_endpoint_pair(edge) for edge in rows}
        missing: list[AssemblyEdge] = []
        for edge in rows:
            if str(edge.get("dual") or "") in {"one_way", "two_way", "pending_dual"}:
                continue
            left_key, right_key = _endpoint_pair(edge)
            if (right_key, left_key) not in pairs:
                missing.append(edge)
        return tuple(missing)


def _endpoint_pair(edge: AssemblyEdge) -> tuple[tuple[str, str], tuple[str, str]]:
    return (_endpoint_key(edge.left), _endpoint_key(edge.right))


def _endpoint_key(endpoint: Mapping[str, Any]) -> tuple[str, str]:
    for key in IDENTITY_KEYS:
        token = str(endpoint.get(key) or "").strip()
        if token:
            return (key, token)
    return ("role", str(endpoint.get("role") or ""))


def _load_edges(folder: Path) -> Iterable[AssemblyEdge]:
    paths = [folder / "edges.jsonl"]
    sheets = folder / "sheets"
    if sheets.is_dir():
        paths.extend(sorted(sheets.glob("*/edges.jsonl")))
    paths.extend(
        path
        for path in sorted(folder.glob("*.jsonl"))
        if path.name not in {"edges.jsonl", "plot_class.jsonl"}
    )
    seen: set[int] = set()
    for path in paths:
        if not path.is_file() or id(path) in seen:
            continue
        seen.add(id(path))
        yield from _iter_edge_file(path)


def _iter_edge_file(path: Path) -> Iterable[AssemblyEdge]:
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
            nested = row.get("edges")
            if isinstance(nested, list):
                for item in nested:
                    if isinstance(item, Mapping):
                        yield AssemblyEdge(item)
                continue
            if str(row.get("schema_id") or "") == SCHEMA_ID:
                yield AssemblyEdge(row)
