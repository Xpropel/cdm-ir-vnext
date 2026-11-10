"""统一记录信封与统一入库 API（未来解析器的存储规矩，见 docs/07）。

后续几何通道（edgeminer 闭合回路、平法解析、TCH 解码、跨页引用网络、
梁板墙构件）产出的新数据一律走这里入库：新数据类型只提供 payload 与
少量定位信息，信封字段（object_type/schema_version/content_hash/
evidence_refs/sheet_ref/derivation）由本模块统一补齐，分区与 manifest
由 ``RecordWriter`` 统一维护——不再各自发明"第 24 个重复物化文件"。

分区约定：
- 页内派生数据 → ``<layer>/by-sheet/<sheet_ref>/<dataset>.jsonl``
  （对齐 sheet-packages 的页维度）；
- 跨页 / 全局数据 → ``<layer>/<dataset>.jsonl``（project 维度）。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping


ENVELOPE_SCHEMA_VERSION = "0.1.0"
PROJECT_SCOPE = "project"
SHEET_SCOPE = "sheet"
_ENVELOPE_OWNED_KEYS = frozenset(
    {
        "schema_version",
        "envelope_version",
        "object_type",
        "sheet_ref",
        "evidence_refs",
        "derivation",
        "payload",
        "object_id",
        "content_hash",
        "revision",
    }
)
_CONTENT_HASH_EXCLUDED = frozenset({"content_hash", "object_id", "revision"})


@dataclass(frozen=True, slots=True)
class Derivation:
    """记录来源：谁产出、从哪些输入、含 LLM 采样元数据（可空）。"""

    origin: str  # e.g. "edgeminer/loop-closure@0.3", "tch/dimension-decoder"
    inputs: tuple[str, ...] = ()
    llm: Mapping[str, Any] | None = None  # model/reasoning_effort/sample_index/cache_hit

    def to_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "origin": self.origin,
            "inputs": list(self.inputs),
        }
        if self.llm is not None:
            record["llm"] = dict(self.llm)
        return record


@dataclass(frozen=True, slots=True)
class RecordEnvelope:
    """一条待入库记录：payload + 信封元数据。"""

    object_type: str
    schema_version: str
    payload: Mapping[str, Any]
    derivation: Derivation
    evidence_refs: tuple[str, ...] = ()
    sheet_ref: str | None = None
    object_id: str | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)

    def to_record(self) -> dict[str, Any]:
        """Final JSONL record; content_hash excludes identity, revision, and itself."""

        record: dict[str, Any] = {
            "schema_version": self.schema_version,
            "envelope_version": ENVELOPE_SCHEMA_VERSION,
            "object_type": self.object_type,
            "sheet_ref": self.sheet_ref,
            "evidence_refs": list(self.evidence_refs),
            "derivation": self.derivation.to_record(),
            "payload": dict(self.payload),
            **{
                key: value
                for key, value in dict(self.extra).items()
                if key not in _ENVELOPE_OWNED_KEYS
            },
        }
        object_id = self.object_id or (
            _identifier(self.object_type)
            + ":"
            + _digest(_canonical(record))
        )
        record["object_id"] = object_id
        record["content_hash"] = _content_hash(record)
        return record


class RecordWriter:
    """统一写入器：按 scope 分区落盘并维护 layer manifest 的 datasets 节。"""

    def __init__(self, project_root: str | Path, layer: str) -> None:
        self.project_root = Path(project_root).expanduser().resolve()
        self.layer = layer
        self.layer_dir = self.project_root / layer

    def write_dataset(
        self,
        dataset: str,
        envelopes: Iterable[RecordEnvelope],
        *,
        scope: str = PROJECT_SCOPE,
        sheet_ref: str | None = None,
    ) -> dict[str, Any]:
        """Write one dataset partition and register it in the layer manifest.

        ``scope="sheet"`` requires ``sheet_ref`` and lands the file under
        ``by-sheet/<sheet_ref>/``; ``scope="project"`` lands at the layer
        root.  Returns the dataset manifest entry (path, count, hash).
        """

        if scope not in (PROJECT_SCOPE, SHEET_SCOPE):
            raise ValueError(f"unsupported scope: {scope!r}")
        if scope == SHEET_SCOPE and not sheet_ref:
            raise ValueError("sheet scope requires sheet_ref")
        if scope == PROJECT_SCOPE and sheet_ref:
            raise ValueError("project scope must not carry sheet_ref")

        relative = self._dataset_path(dataset, scope, sheet_ref)
        path = self.layer_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)

        digest = hashlib.sha256()
        count = 0
        temporary = path.with_name(path.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as stream:
            for envelope in envelopes:
                if scope == SHEET_SCOPE and envelope.sheet_ref != sheet_ref:
                    raise ValueError(
                        "record sheet_ref does not match partition sheet_ref: "
                        f"{envelope.sheet_ref!r} != {sheet_ref!r}"
                    )
                line = json.dumps(
                    envelope.to_record(),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                stream.write(line)
                stream.write("\n")
                digest.update(line.encode("utf-8"))
                digest.update(b"\n")
                count += 1
        temporary.replace(path)

        entry = {
            "path": relative,
            "scope": scope,
            "sheet_ref": sheet_ref,
            "record_count": count,
            "content_sha256": digest.hexdigest(),
            "envelope_version": ENVELOPE_SCHEMA_VERSION,
        }
        self._register_dataset(dataset, scope, sheet_ref, entry)
        return entry

    def _dataset_path(
        self, dataset: str, scope: str, sheet_ref: str | None
    ) -> str:
        filename = f"{_safe_name(dataset)}.jsonl"
        if scope == SHEET_SCOPE:
            return f"by-sheet/{_safe_name(str(sheet_ref))}/{filename}"
        return filename

    def _register_dataset(
        self,
        dataset: str,
        scope: str,
        sheet_ref: str | None,
        entry: Mapping[str, Any],
    ) -> None:
        manifest_path = self.layer_dir / "manifest.json"
        manifest: dict[str, Any] = {}
        if manifest_path.is_file():
            try:
                loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ValueError(
                    "layer manifest is not valid JSON and will not be overwritten: "
                    f"{manifest_path}"
                ) from exc
            if not isinstance(loaded, dict):
                raise ValueError(
                    "layer manifest must be a JSON object and will not be overwritten: "
                    f"{manifest_path}"
                )
            manifest = loaded
        manifest.setdefault("package_kind", f"cdm-ir-{_safe_name(self.layer)}")
        manifest.setdefault("envelope_version", ENVELOPE_SCHEMA_VERSION)
        datasets = manifest.setdefault("datasets", {})
        key = (
            f"{dataset}@{sheet_ref}" if scope == SHEET_SCOPE else dataset
        )
        datasets[key] = dict(entry)
        temporary = manifest_path.with_name(manifest_path.name + ".tmp")
        temporary.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(manifest_path)


def iter_dataset(
    project_root: str | Path,
    layer: str,
    dataset: str,
    *,
    sheet_ref: str | None = None,
) -> Iterable[dict[str, Any]]:
    """Read back one dataset partition (or every sheet partition when
    ``sheet_ref`` is omitted for a sheet-scoped dataset)."""

    layer_dir = Path(project_root).expanduser().resolve() / layer
    filename = f"{_safe_name(dataset)}.jsonl"
    candidates: list[Path] = []
    if sheet_ref is not None:
        candidates.append(
            layer_dir / "by-sheet" / _safe_name(sheet_ref) / filename
        )
    else:
        project_file = layer_dir / filename
        if project_file.is_file():
            candidates.append(project_file)
        by_sheet = layer_dir / "by-sheet"
        if by_sheet.is_dir():
            candidates.extend(sorted(by_sheet.glob(f"*/{filename}")))
    for path in candidates:
        if not path.is_file():
            continue
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if line.strip():
                    yield json.loads(line)


def verify_dataset(
    project_root: str | Path,
    layer: str,
) -> dict[str, Any]:
    """Re-hash every registered dataset partition against its manifest entry."""

    layer_dir = Path(project_root).expanduser().resolve() / layer
    manifest_path = layer_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    results: dict[str, Any] = {}
    intact = True
    for key, entry in (manifest.get("datasets") or {}).items():
        path = layer_dir / str(entry.get("path"))
        digest = hashlib.sha256()
        if path.is_file():
            digest.update(path.read_bytes())
            current = digest.hexdigest()
        else:
            current = None
        ok = current == entry.get("content_sha256")
        intact = intact and ok
        results[key] = {"path": str(path), "intact": ok}
    results["all_intact"] = intact
    return results


def _identifier(object_type: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "-", object_type).lower()


def _safe_name(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff.]+", "_", value)


def _content_hash(record: Mapping[str, Any]) -> str:
    content = {
        key: value
        for key, value in record.items()
        if key not in _CONTENT_HASH_EXCLUDED
    }
    return hashlib.sha256(_canonical(content).encode("utf-8")).hexdigest()


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _canonical(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
