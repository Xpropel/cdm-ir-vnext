"""documents → knowledge 证据下钻：文本块 / cell_ref → 实体 source-record。

不调 LLM。索引只读 documents 已有的 ``source_refs``（builder._source_ref），
再交给 ``source_record_refs`` 收成规范 ``source-record:libredwg:<rev>:<handle>``。
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Mapping

from cdm_ir.core.io import read_jsonl, write_json

from .common import (
    canonical_source_record_id,
    is_canonical_source_record,
    source_record_refs,
    source_record_revision,
)

NOTES_RULES_FILENAME = "notes_rules.json"
STRUCTURED_TABLES_FILENAME = "structured_tables.json"
PROJECT_DATUMS_FILENAME = "project_datums.json"
SCOPE_BINDINGS_FILENAME = "scope_bindings.json"


class DocumentSourceIndex:
    """annotation / note_item / table cell → 实体级 source-record。"""

    def __init__(
        self,
        *,
        revision: str | None,
        by_id: Mapping[str, tuple[str, ...]],
    ) -> None:
        self.revision = revision
        self._by_id = {str(key): tuple(refs) for key, refs in by_id.items() if key}

    def lookup(self, key: Any) -> list[str]:
        if isinstance(key, Mapping):
            found: list[str] = []
            for candidate in (
                key.get("source_record_id"),
                key.get("annotation_id"),
                key.get("observation_id"),
                key.get("table_cell_id"),
                key.get("cell_ref"),
                key.get("handle"),
            ):
                for ref in self.lookup(candidate):
                    if ref not in found:
                        found.append(ref)
            return found
        text = str(key or "").strip()
        if not text:
            return []
        return list(self._by_id.get(text) or ())


def load_document_source_index(
    documents_dir: str | Path,
) -> DocumentSourceIndex:
    """从 annotations / tables / note_items 建下钻表。"""

    documents_path = Path(documents_dir).expanduser().resolve()
    raw_entries: list[tuple[list[str], Any]] = []
    revisions: Counter[str] = Counter()

    def take_revision(source_refs: Any) -> None:
        for item in source_refs or ():
            sid = (
                item.get("source_record_id")
                if isinstance(item, Mapping)
                else item
            )
            rev = source_record_revision(sid)
            if rev:
                revisions[rev] += 1

    def add_entry(keys: Iterable[Any], source_refs: Any) -> None:
        take_revision(source_refs)
        cleaned = [str(key).strip() for key in keys if key not in (None, "")]
        if cleaned:
            raw_entries.append((cleaned, source_refs))

    for record in read_jsonl(documents_path / "annotations.jsonl"):
        add_entry(
            (
                record.get("annotation_id"),
                record.get("annotation_ref"),
            ),
            record.get("source_refs"),
        )
    for record in read_jsonl(documents_path / "note_items.jsonl"):
        add_entry(
            (
                record.get("observation_id"),
                record.get("note_item_id"),
            ),
            record.get("source_refs"),
        )
        add_entry(
            record.get("source_annotation_refs") or (),
            record.get("source_refs"),
        )
    cell_ref_owners: dict[str, set[str]] = {}
    for record in read_jsonl(documents_path / "tables.jsonl"):
        if record.get("object_type") == "TableCell":
            table_ref = str(record.get("table_ref") or "")
            cell_ref = (
                f"r{int(record.get('row_index') or 0)}"
                f"c{int(record.get('column_index') or 0)}"
            )
            add_entry(
                (
                    record.get("table_cell_id"),
                    f"{table_ref}:{cell_ref}" if table_ref else None,
                    cell_ref,
                ),
                record.get("source_refs"),
            )
            if record.get("source_refs"):
                cell_ref_owners.setdefault(cell_ref, set()).add(table_ref)

    revision = revisions.most_common(1)[0][0] if revisions else None
    by_id: dict[str, list[str]] = {}

    def store(key: str, refs: Iterable[str]) -> None:
        bucket = by_id.setdefault(key, [])
        for ref in refs:
            if ref and ref not in bucket:
                bucket.append(ref)

    for keys, source_refs in raw_entries:
        refs = source_record_refs(source_refs, revision=revision)
        for key in keys:
            store(key, refs)

    # 跨表重复的裸 cell_ref 不能乱跳，只保留「全库唯一」的。
    for cell_ref, tables in cell_ref_owners.items():
        if len(tables) != 1:
            by_id.pop(cell_ref, None)

    return DocumentSourceIndex(
        revision=revision,
        by_id={key: tuple(refs) for key, refs in by_id.items()},
    )


def merge_entity_evidence_refs(
    record: dict[str, Any],
    index: DocumentSourceIndex,
    extra_keys: Iterable[Any] = (),
) -> int:
    """就地把 evidence_refs 补到实体级，返回新写入的规范引用数。"""

    before = [str(item) for item in (record.get("evidence_refs") or [])]
    merged = source_record_refs(
        before,
        revision=index.revision,
        document_index=index,
    )
    for key in extra_keys:
        for hopped in index.lookup(key):
            if hopped not in merged:
                merged.append(hopped)
        canonical = canonical_source_record_id(key, revision=index.revision)
        if canonical and canonical not in merged:
            merged.append(canonical)
    record["evidence_refs"] = merged
    return sum(
        1
        for ref in merged
        if is_canonical_source_record(ref) and ref not in before
    )


def enrich_notes_rules(
    payload: Mapping[str, Any],
    index: DocumentSourceIndex,
) -> int:
    added = 0
    for rule in payload.get("rules") or []:
        if isinstance(rule, dict):
            added += merge_entity_evidence_refs(
                rule, index, extra_keys=(rule.get("rule_id"),)
            )
    return added


def enrich_structured_tables(
    payload: Mapping[str, Any],
    index: DocumentSourceIndex,
) -> int:
    added = 0
    for table in payload.get("tables") or []:
        if not isinstance(table, dict):
            continue
        table_id = str(table.get("table_id") or "")
        for section in (table.get("sections") or {}).values():
            if not isinstance(section, dict):
                continue
            note = section.get("embedment_note")
            if isinstance(note, dict):
                added += merge_entity_evidence_refs(
                    note,
                    index,
                    extra_keys=_cell_keys(table_id, note.get("cells")),
                )
            for row in section.get("rows") or []:
                if isinstance(row, dict):
                    added += merge_entity_evidence_refs(
                        row,
                        index,
                        extra_keys=_cell_keys(table_id, row.get("cells")),
                    )
    return added


def enrich_project_datums(
    payload: Mapping[str, Any],
    index: DocumentSourceIndex,
) -> int:
    added = 0
    datums = payload.get("datums")
    if isinstance(datums, Mapping):
        for item in datums.values():
            if isinstance(item, dict):
                added += merge_entity_evidence_refs(item, index)
    for candidate in payload.get("candidates") or []:
        if isinstance(candidate, dict):
            added += merge_entity_evidence_refs(
                candidate, index, extra_keys=(candidate.get("candidate_id"),)
            )
    return added


def enrich_scope_bindings(
    payload: Mapping[str, Any],
    index: DocumentSourceIndex,
) -> int:
    added = 0
    for rule in payload.get("rules") or []:
        if isinstance(rule, dict):
            added += merge_entity_evidence_refs(
                rule, index, extra_keys=(rule.get("rule_id"),)
            )
    return added


def backfill_reading_entity_refs(
    knowledge_dir: str | Path,
    documents_dir: str | Path,
) -> dict[str, Any]:
    """离线回填已有 knowledge：不调 LLM，只补实体级 evidence_refs。"""

    knowledge_path = Path(knowledge_dir).expanduser().resolve()
    documents_path = Path(documents_dir).expanduser().resolve()
    index = load_document_source_index(documents_path)
    jobs = (
        (NOTES_RULES_FILENAME, enrich_notes_rules),
        (STRUCTURED_TABLES_FILENAME, enrich_structured_tables),
        (PROJECT_DATUMS_FILENAME, enrich_project_datums),
        (SCOPE_BINDINGS_FILENAME, enrich_scope_bindings),
    )
    files: list[dict[str, Any]] = []
    added_total = 0
    for filename, enrich in jobs:
        path = knowledge_path / filename
        if not path.is_file():
            continue
        payload = _read_json(path)
        added = enrich(payload, index)
        if added:
            write_json(path, payload)
        added_total += added
        files.append({"file": filename, "entity_refs_added": added})
    return {
        "schema_version": "0.1.0",
        "object_type": "ReadingEntityRefBackfill",
        "documents_dir": str(documents_path),
        "knowledge_dir": str(knowledge_path),
        "revision": index.revision,
        "entity_refs_added": added_total,
        "files": files,
    }


def _cell_keys(table_id: str, cells: Any) -> list[str]:
    keys: list[str] = []
    for cell in cells or ():
        text = str(cell or "").strip()
        if not text:
            continue
        keys.append(text)
        if table_id:
            keys.append(f"{table_id}:{text}")
    return keys


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload if isinstance(payload, dict) else {}


def note_item_evidence_refs(
    record: Mapping[str, Any],
    index: DocumentSourceIndex | None,
) -> list[str]:
    """说明条目：source_refs 再补 annotation / observation 一跳。"""

    refs = source_record_refs(
        list(record.get("source_refs") or ())
        + list(record.get("source_annotation_refs") or ()),
        revision=None if index is None else index.revision,
        document_index=index,
    )
    if index is not None:
        for hopped in index.lookup(record.get("observation_id")):
            if hopped not in refs:
                refs.append(hopped)
    return refs


