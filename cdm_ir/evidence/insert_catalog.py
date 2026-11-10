"""INSERT 块名与内部构成：构建期从 raw LibreDWG 投影，查询期只读目录。"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdm_ir.core.facts import CadFacts
from cdm_ir.evidence.linetype_resolve import raw_handle_key

SKIP_COMPOSITION_DXF = frozenset({"BLOCK", "ENDBLK", "BLOCK_HEADER"})


def _composition_from_entities(entities: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for entity in entities:
        dxf = str(entity.get("dxf") or "").upper()
        if not dxf or dxf in SKIP_COMPOSITION_DXF:
            continue
        counts[dxf] = counts.get(dxf, 0) + 1
    return dict(sorted(counts.items()))


def _composition_signature(composition: Mapping[str, int]) -> tuple[str, ...]:
    return tuple(f"{dxf}:{count}" for dxf, count in sorted(composition.items()))


def build_insert_catalog(
    raw_objects: Sequence[Mapping[str, Any]],
    facts: CadFacts | None = None,
) -> dict[str, dict[str, Any]]:
    """INSERT handle → block_name + composition_signature。只在构建期调用。"""

    header_names: dict[str, str] = {}
    header_dxf: dict[str, str] = {}
    for record in raw_objects:
        dxf = str(record.get("entity") or record.get("object") or "").upper()
        handle = raw_handle_key(record.get("handle"))
        if not handle:
            continue
        header_dxf[handle] = dxf
        if dxf in {"BLOCK_HEADER", "BLOCK"}:
            name = str(record.get("name") or "").strip()
            if name:
                header_names[handle] = name

    owner_entities: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if facts is not None:
        for item in facts.objects:
            owner = str(item.get("owner_ref") or "")
            if owner.startswith("cad:"):
                owner_entities[owner[4:].upper()].append(item)
    if not owner_entities:
        for record in raw_objects:
            dxf = str(record.get("entity") or record.get("object") or "").upper()
            if dxf in SKIP_COMPOSITION_DXF:
                continue
            owner = raw_handle_key(record.get("ownerhandle") or record.get("owner"))
            if owner:
                owner_entities[owner].append({"dxf": dxf})

    composition_by_header: dict[str, dict[str, int]] = {}
    for handle, entities in owner_entities.items():
        composition_by_header[handle] = _composition_from_entities(entities)

    catalog: dict[str, dict[str, Any]] = {}
    for record in raw_objects:
        dxf = str(record.get("entity") or record.get("object") or "").upper()
        if dxf != "INSERT":
            continue
        handle = raw_handle_key(record.get("handle"))
        if not handle:
            continue
        definition = raw_handle_key(record.get("block_header") or record.get("block"))
        name = header_names.get(definition, "")
        composition = dict(composition_by_header.get(definition) or {})
        catalog[handle] = {
            "block_name": name,
            "definition_handle": definition,
            "composition": composition,
            "composition_signature": list(_composition_signature(composition)),
        }
    return catalog


def insert_meta_for_handle(
    catalog: Mapping[str, Mapping[str, Any]],
    handle: str,
) -> dict[str, Any] | None:
    key = raw_handle_key(handle) or str(handle or "").upper()
    row = catalog.get(key)
    return dict(row) if row else None


def apply_insert_meta(record: dict[str, Any], meta: Mapping[str, Any] | None) -> dict[str, Any]:
    if not meta:
        return record
    if not record.get("block_name"):
        record["block_name"] = str(meta.get("block_name") or "")
    if not record.get("composition_signature"):
        record["composition"] = dict(meta.get("composition") or {})
        record["composition_signature"] = list(meta.get("composition_signature") or [])
    if meta.get("definition_handle") and not record.get("definition_handle"):
        record["definition_handle"] = meta.get("definition_handle")
    return record


def catalog_subset_for_handles(
    catalog: Mapping[str, Mapping[str, Any]],
    handles: Sequence[str],
) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for handle in handles:
        meta = insert_meta_for_handle(catalog, handle)
        if meta is None:
            continue
        found[raw_handle_key(handle) or str(handle).upper()] = meta
    return found


def load_project_insert_catalog(root: Path) -> dict[str, dict[str, Any]]:
    path = Path(root) / "presenter-view" / "insert_catalog.json"
    if not path.is_file():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("inserts") if isinstance(payload, Mapping) else None
    if not isinstance(rows, Mapping):
        return {}
    return {str(key).upper(): dict(value) for key, value in rows.items() if isinstance(value, Mapping)}


def write_project_insert_catalog(root: Path, catalog: Mapping[str, Mapping[str, Any]]) -> Path:
    out = Path(root) / "presenter-view" / "insert_catalog.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_id": "cdm.presenter_view.insert_catalog/1.0.0",
        "schema_version": "1.0.0",
        "inserts": {
            key: dict(catalog[key])
            for key in sorted(catalog)
        },
    }
    out.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return out


def ensure_insert_catalogs(destination: str | Path) -> dict[str, Any]:
    """给已落盘的 presenter-view 补 INSERT 目录，不改 entities.jsonl 字节。"""

    dest = Path(destination).expanduser().resolve()
    sheets_root = dest / "presenter-view" / "sheets"
    if not sheets_root.is_dir():
        return {"status": "missing_presenter_view"}
    catalog = load_project_insert_catalog(dest)
    if not catalog:
        catalog = _catalog_from_raw(dest)
        if catalog:
            write_project_insert_catalog(dest, catalog)
    if not catalog:
        return {"status": "empty"}
    patched = 0
    named = 0
    for sheet_dir in sorted(path for path in sheets_root.iterdir() if path.is_dir()):
        index_path = sheet_dir / "index.json"
        entities_path = sheet_dir / "entities.jsonl"
        if not index_path.is_file() or not entities_path.is_file():
            continue
        handles = _insert_handles(entities_path)
        subset = catalog_subset_for_handles(catalog, handles)
        named += sum(1 for row in subset.values() if _is_named(row.get("block_name")))
        index = json.loads(index_path.read_text(encoding="utf-8"))
        if index.get("insert_catalog") == subset:
            continue
        index["insert_catalog"] = subset
        index_path.write_text(
            json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        patched += 1
    return {
        "status": "ok",
        "insert_count": len(catalog),
        "named_count": sum(1 for row in catalog.values() if _is_named(row.get("block_name"))),
        "sheets_patched": patched,
        "sheet_named": named,
    }


def named_insert_count(records: Sequence[Mapping[str, Any]]) -> int:
    return sum(1 for item in records if _is_named(item.get("block_name")))


def _is_named(value: Any) -> bool:
    text = str(value or "").strip()
    return bool(text) and text != "?"


def _insert_handles(entities_path: Path) -> list[str]:
    found: list[str] = []
    with entities_path.open(encoding="utf-8") as handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            row = json.loads(text)
            if str(row.get("dxf") or "").upper() != "INSERT":
                continue
            token = str(row.get("handle") or "")
            if token:
                found.append(token)
    return found


def _catalog_from_raw(destination: Path) -> dict[str, dict[str, Any]]:
    from cdm_ir.preview.cli import _cad_ir_root, _libredwg_raw_path
    from cdm_ir.preview.sheet_underlay import load_libredwg_document

    try:
        cad_ir = _cad_ir_root(destination)
        raw_file = _libredwg_raw_path(cad_ir)
    except FileNotFoundError:
        return {}
    objects, _header = load_libredwg_document(raw_file)
    try:
        from cdm_ir.core.facts import load_cad_facts

        facts = load_cad_facts(cad_ir)
    except (OSError, FileNotFoundError, ValueError):
        facts = None
    return build_insert_catalog(objects, facts)
