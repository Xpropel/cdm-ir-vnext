"""Project digest: a disposable projection of Ground intake facts."""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from jsonschema import Draft202012Validator

from cdm_ir.ground.models import GroundFact
from cdm_ir.kernel.contracts import canonical_hash, revision_id


SCHEMA_VERSION = "1.0.0"
DIGEST_PRODUCER = "digest.project@1.0.0"
SCHEMA_PATH = Path(__file__).parents[2] / "schemas" / "vnext" / "project-digest.schema.json"
INTAKE_KINDS = frozenset({
    "sheet_inventory",
    "sheet_catalog",
    "sheet_region",
    "detected_sheet_region",
    "title_block",
})
FORBIDDEN_KEYS = frozenset({
    "png_url", "path", "geometry_relpath", "image", "data:",
})
MAX_SHEETS = 80
MAX_REGIONS = 200
SUMMARY_SHEETS = 12


def load_digest_schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def latest_intake_facts(store: Any) -> dict[str, GroundFact]:
    latest: dict[str, GroundFact] = {}
    if store is None:
        return latest
    for item in store.iter_records():
        if not isinstance(item, GroundFact) or item.fact_kind not in INTAKE_KINDS:
            continue
        current = latest.get(item.stable_key)
        if current is None or item.revision > current.revision:
            latest[item.stable_key] = item
    return latest


def digest_source_hash(store: Any) -> str:
    rows = []
    for fact in latest_intake_facts(store).values():
        record = fact.to_record()
        rows.append({
            "record_id": str(record["record_id"]),
            "revision": int(record["revision"]),
        })
    return _rows_hash(rows)


def _rows_hash(rows: list[dict[str, Any]]) -> str:
    rows.sort(key=lambda item: (item["record_id"], item["revision"]))
    return canonical_hash(rows)


_INTAKE_LINE = re.compile(
    rb'"fact_kind"\s*:\s*"(?:' + b"|".join(re.escape(kind.encode()) for kind in sorted(INTAKE_KINDS)) + rb')"'
)


class GroundIntakeHashes:
    """``digest_source_hash`` of Ground streams read as they grow. Ground only appends, so each
    stream keeps its latest intake records and the bytes read: an append parses just the new
    lines, a stream that shrank or was replaced (another inode) is read again. A full pass
    over a real project's Ground (hundreds of MB, every record deserialized) takes seconds, and
    every extractor call appends to it. ``parsed_bytes`` counts the bytes read."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._streams: dict[Path, tuple[int, int, dict[str, tuple[str, int]]]] = {}
        self.parsed_bytes = 0

    def __call__(self, path: Path) -> str:
        path = Path(path)
        with self._lock:
            inode = path.stat().st_ino
            known = self._streams.get(path)
            offset, latest = (known[1], dict(known[2])) if known and known[0] == inode else (0, {})
            with path.open("rb") as stream:
                if stream.seek(0, 2) < offset:
                    offset, latest = 0, {}
                stream.seek(offset)
                for line in stream:
                    if not line.endswith(b"\n"):  # an append still being written
                        break
                    offset += len(line)
                    self.parsed_bytes += len(line)
                    if not _INTAKE_LINE.search(line):
                        continue
                    record = json.loads(line)
                    if record.get("record_type") != "GroundFact" or record.get("fact_kind") not in INTAKE_KINDS:
                        continue
                    key, revision = str(record["stable_key"]), int(record["revision"])
                    if key not in latest or revision > latest[key][1]:
                        latest[key] = (str(record.get("record_id") or revision_id(key, revision)), revision)
            self._streams[path] = (inode, offset, latest)
        return _rows_hash([{"record_id": record_id, "revision": revision} for record_id, revision in latest.values()])


ground_intake_hash = GroundIntakeHashes()


def census_drawing_ids(facts: Mapping[str, GroundFact]) -> set[str] | None:
    """The pages the newest census counted, or None when it never ran.

    Ground is append-only and a ``sheet_catalog`` key is minted from the drawing
    id, so a page whose id changes shape leaves its old key behind for good and
    is projected twice for the life of the project. The census states the set it
    saw in the same pass that writes those keys, which makes it the one record
    that can say a drawing id is no longer a page of this project.
    """

    inventories = [item for item in facts.values() if item.fact_kind == "sheet_inventory"]
    if not inventories:
        return None
    newest = max(inventories, key=lambda item: item.revision)
    listed = _value(newest).get("drawing_ids")
    if not isinstance(listed, (list, tuple)):
        return None
    return {str(item) for item in listed if str(item)}


def build_project_digest(store: Any, project_ref: str) -> dict[str, Any]:
    facts = latest_intake_facts(store)
    counted = census_drawing_ids(facts)

    def _counted(item: GroundFact) -> bool:
        return counted is None or str(_value(item).get("drawing_id") or "") in counted

    catalogs = [
        item for item in facts.values() if item.fact_kind == "sheet_catalog" and _counted(item)
    ]
    regions = [
        item for item in facts.values() if item.fact_kind == "sheet_region" and _counted(item)
    ]
    titles = [
        item for item in facts.values() if item.fact_kind == "title_block" and _counted(item)
    ]
    catalogs.sort(key=lambda item: str(_value(item).get("drawing_id") or ""))
    regions.sort(key=lambda item: (
        str(_value(item).get("drawing_id") or ""),
        str(_value(item).get("region_id") or ""),
    ))
    titles.sort(key=lambda item: str(_value(item).get("drawing_id") or ""))
    title_by_drawing = {
        str(_value(item).get("drawing_id") or ""): item for item in titles
    }
    region_counts: dict[str, int] = {}
    for item in regions:
        drawing = str(_value(item).get("drawing_id") or "")
        region_counts[drawing] = region_counts.get(drawing, 0) + 1
    warnings: list[str] = []
    sheet_rows: list[dict[str, Any]] = []
    for item in catalogs[:MAX_SHEETS]:
        payload = _value(item)
        drawing_id = str(payload.get("drawing_id") or "")
        title_fact = title_by_drawing.get(drawing_id)
        title_payload = _value(title_fact) if title_fact is not None else {}
        sheet_rows.append({
            "drawing_id": drawing_id,
            "title": str(title_payload.get("title") or payload.get("title") or drawing_id),
            "discipline": str(title_payload.get("discipline") or "unknown"),
            "scale": _nullable_str(title_payload.get("scale")),
            "region_count": int(region_counts.get(drawing_id) or 0),
            "view_channels": [
                str(channel)
                for channel in (payload.get("view_channels") or ())
                if str(channel)
            ],
            "fact_ref": str(item.to_record()["record_id"]),
        })
    if len(catalogs) > MAX_SHEETS:
        warnings.append("digest_sheets_truncated")
    region_rows: list[dict[str, Any]] = []
    for item in regions[:MAX_REGIONS]:
        payload = _value(item)
        box = payload.get("bbox")
        if not isinstance(box, list) or len(box) != 4:
            continue
        region_rows.append({
            "drawing_id": str(payload.get("drawing_id") or ""),
            "region_id": str(payload.get("region_id") or ""),
            "label": str(payload.get("label") or payload.get("region_id") or ""),
            "bbox": [float(part) for part in box],
            "unit": _nullable_str(item.unit),
            "fact_ref": str(item.to_record()["record_id"]),
        })
    if len(regions) > MAX_REGIONS:
        warnings.append("digest_regions_truncated")
    title_rows: list[dict[str, Any]] = []
    for item in titles[:MAX_SHEETS]:
        payload = _value(item)
        title_rows.append({
            "drawing_id": str(payload.get("drawing_id") or ""),
            "drawing_number": _nullable_str(payload.get("drawing_number")),
            "title": str(payload.get("title") or ""),
            "discipline": str(payload.get("discipline") or "unknown"),
            "scale": _nullable_str(payload.get("scale")),
            "fact_ref": str(item.to_record()["record_id"]),
        })
    digest = {
        "schema_version": SCHEMA_VERSION,
        "project_ref": project_ref,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_revision_hash": digest_source_hash(store),
        "producer": DIGEST_PRODUCER,
        "sheet_count": len(catalogs),
        "sheets": sheet_rows,
        "regions": region_rows,
        "title_blocks": title_rows,
        "coverage": {
            "sheets": bool(catalogs),
            "regions": bool(regions),
            "title_blocks": bool(titles),
        },
        "warnings": warnings,
    }
    validate_digest(digest)
    return digest


def summarize_digest(
    digest: Mapping[str, Any], *, max_sheets: int = SUMMARY_SHEETS
) -> dict[str, Any]:
    sheets = [
        {
            "drawing_id": str(item.get("drawing_id") or ""),
            "title": str(item.get("title") or ""),
            "discipline": str(item.get("discipline") or "unknown"),
            "region_count": int(item.get("region_count") or 0),
        }
        for item in (digest.get("sheets") or ())
        if isinstance(item, Mapping)
    ]
    truncated = len(sheets) > max_sheets
    warnings = [str(item) for item in (digest.get("warnings") or ()) if str(item).strip()]
    if truncated:
        sheets = sheets[:max_sheets]
        warnings.append("digest_truncated")
    return {
        "sheet_count": int(digest.get("sheet_count") or 0),
        "sheets": sheets,
        "truncated": truncated,
        "coverage": dict(digest.get("coverage") or {}),
        "warnings": warnings,
    }


def validate_digest(payload: Mapping[str, Any]) -> None:
    _assert_no_forbidden(payload)
    Draft202012Validator(load_digest_schema()).validate(dict(payload))


def _assert_no_forbidden(value: Any, trail: tuple[str, ...] = ()) -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            lowered = str(key).casefold()
            if lowered in FORBIDDEN_KEYS or lowered.endswith("_path"):
                raise ValueError(f"forbidden digest field: {'.'.join((*trail, str(key)))}")
            _assert_no_forbidden(child, (*trail, str(key)))
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            _assert_no_forbidden(child, (*trail, str(index)))
    elif isinstance(value, str) and value.strip().casefold().startswith("data:"):
        raise ValueError("inline media is forbidden in digest")


def _value(fact: GroundFact | None) -> Mapping[str, Any]:
    if fact is None:
        return {}
    raw = fact.value
    return raw if isinstance(raw, Mapping) else {}


def _nullable_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


__all__ = [
    "DIGEST_PRODUCER",
    "SCHEMA_VERSION",
    "build_project_digest",
    "census_drawing_ids",
    "digest_source_hash",
    "latest_intake_facts",
    "summarize_digest",
    "validate_digest",
]
