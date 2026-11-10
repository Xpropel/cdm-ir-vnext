"""A locator-only SQLite index over the canonical Ground JSONL stream."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from cdm_ir.kernel.contracts import verify_content_hash


SCHEMA_VERSION = "1.1.0"


def build_ground_index(
    ground_jsonl: str | Path,
    database_path: str | Path,
) -> dict[str, Any]:
    ground = Path(ground_jsonl).expanduser().resolve()
    database = Path(database_path).expanduser().resolve()
    if not ground.is_file():
        raise FileNotFoundError(ground)
    database.parent.mkdir(parents=True, exist_ok=True)
    temporary = database.with_name(database.name + ".tmp")
    if temporary.exists():
        temporary.unlink()
    connection = sqlite3.connect(temporary)
    try:
        summary = _populate_ground_index(connection, ground, database)
        connection.commit()
    except BaseException:
        connection.rollback()
        if temporary.exists():
            temporary.unlink()
        raise
    finally:
        connection.close()
    temporary.replace(database)
    return summary


def _populate_ground_index(
    connection: sqlite3.Connection, ground: Path, database: Path
) -> dict[str, Any]:
    connection.execute("PRAGMA foreign_keys=ON")
    _create_schema(connection)
    fts_mode = _create_search(connection)
    resource_path = os.path.relpath(ground, database.parent)
    connection.execute(
        "INSERT INTO resources(resource_id, relative_path) VALUES(1, ?)",
        (resource_path,),
    )
    fact_count = relation_count = spatial_count = 0
    with ground.open("rb") as stream:
        while True:
            offset = stream.tell()
            line = stream.readline()
            if not line:
                break
            if not line.strip():
                continue
            record = json.loads(line)
            verify_content_hash(record)
            scope = record.get("scope") or {}
            fact_kind, namespace, value = _index_fields(record)
            legacy = value.get("legacy_lineage") if isinstance(value.get("legacy_lineage"), Mapping) else {}
            availability = str(value.get("availability") or "available")
            engine = str(value.get("engine") or record.get("producer") or "unknown")
            evidence_class = _evidence_class(record, fact_kind, value)
            title = _title(record)
            coordinate_system_ref = (
                record.get("coordinate_system_ref")
                or value.get("coordinate_system_ref")
                or value.get("coordinate_frame_ref")
            )
            unit = record.get("unit") or value.get("unit")
            source_revision_hash = record.get("source_revision_hash") or (
                f"derived:{record['content_hash']}"
                if record.get("record_type") == "DeterministicDerivation"
                else "unknown:ground-source-revision"
            )
            cursor = connection.execute(
                """
                INSERT INTO facts(
                    record_id, stable_key, revision, resource_id, byte_offset,
                    byte_length, content_hash, project_ref, drawing_ref,
                    sheet_ref, region_ref, discipline, fact_kind, source_namespace,
                    producer, origin, status, availability, coordinate_system_ref,
                    unit, source_revision_hash, legacy_id, engine,
                    evidence_class, title
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    record["record_id"], record["stable_key"], record["revision"], 1,
                    offset, len(line), record["content_hash"], scope.get("project_ref"),
                    scope.get("drawing_ref"), scope.get("sheet_ref"), scope.get("region_ref"),
                    scope.get("discipline"), fact_kind, namespace,
                    record.get("producer"), record.get("origin"), record.get("status"),
                    availability, coordinate_system_ref, unit,
                    source_revision_hash, legacy.get("legacy_id"), engine,
                    evidence_class, title,
                ),
            )
            fact_rowid = int(cursor.lastrowid)
            fact_count += 1
            search_text = _search_text(record)
            if search_text:
                connection.execute(
                    "INSERT INTO fact_search(rowid, record_id, search_text) VALUES(?,?,?)",
                    (fact_rowid, record["record_id"], search_text),
                )
            for relation_type, target in _relations(record):
                cursor = connection.execute(
                    "INSERT OR IGNORE INTO relations(source_record_id, relation_type, target_ref) VALUES(?,?,?)",
                    (record["record_id"], relation_type, target),
                )
                relation_count += max(0, cursor.rowcount)
            bbox = _find_bbox(value)
            if bbox is not None:
                min_x, min_y, min_z, max_x, max_y, max_z = bbox
                connection.execute(
                    """INSERT INTO fact_bounds(
                        fact_rowid, min_x, max_x, min_y, max_y, min_z, max_z
                    ) VALUES(?,?,?,?,?,?,?)""",
                    (fact_rowid, min_x, max_x, min_y, max_y, min_z, max_z),
                )
                spatial_count += 1
    connection.executemany(
        "INSERT INTO metadata(key, value) VALUES(?, ?)",
        (
            ("schema_version", SCHEMA_VERSION),
            ("fts_mode", fts_mode),
            ("payload_policy", "canonical_jsonl_locator_only"),
        ),
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "facts": fact_count,
        "relations": relation_count,
        "spatial_entries": spatial_count,
        "fts_mode": fts_mode,
        "payload_policy": "canonical_jsonl_locator_only",
        "ground_resource": resource_path,
    }


class GroundIndex:
    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path).expanduser().resolve()

    def get(self, record_id: str) -> dict[str, Any] | None:
        found = self.get_many((record_id,))
        return found[0] if found else None

    def get_many(self, record_ids: Sequence[str]) -> list[dict[str, Any] | None]:
        """Load records in request order on one SQLite connection and one JSONL handle per resource."""

        ids = [str(item) for item in record_ids]
        if not ids:
            return []
        locators: dict[str, tuple[str, int, int]] = {}
        unique = list(dict.fromkeys(ids))
        with closing(self._connect()) as connection:
            for start in range(0, len(unique), 400):
                chunk = unique[start:start + 400]
                marks = ",".join("?" * len(chunk))
                rows = connection.execute(
                    """SELECT facts.record_id, resources.relative_path,
                              facts.byte_offset, facts.byte_length
                       FROM facts JOIN resources USING(resource_id)
                       WHERE facts.record_id IN (""" + marks + ")",
                    chunk,
                ).fetchall()
                for row in rows:
                    locators[str(row[0])] = (str(row[1]), int(row[2]), int(row[3]))
        loaded: dict[str, dict[str, Any]] = {}
        by_resource: dict[str, list[tuple[str, int, int]]] = {}
        for record_id, (relative, offset, length) in locators.items():
            by_resource.setdefault(relative, []).append((record_id, offset, length))
        for relative, items in by_resource.items():
            resource = (self.database_path.parent / relative).resolve()
            ordered = sorted(items, key=lambda item: item[1])
            with resource.open("rb") as stream:
                for record_id, offset, length in ordered:
                    loaded[record_id] = self._read_locator((relative, offset, length), stream)
        return [loaded.get(record_id) for record_id in ids]

    def query(
        self,
        *,
        project_ref: str | None = None,
        sheet_ref: str | None = None,
        region_ref: str | None = None,
        drawing_ref: str | None = None,
        discipline: str | None = None,
        fact_kinds: Sequence[str] = (),
        evidence_classes: Sequence[str] = (),
        source_namespace: str | None = None,
        producer: str | None = None,
        engine: str | None = None,
        availability: str | None = None,
        coordinate_system_ref: str | None = None,
        unit: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        for column, value in (
            ("project_ref", project_ref), ("sheet_ref", sheet_ref),
            ("region_ref", region_ref), ("drawing_ref", drawing_ref),
            ("discipline", discipline), ("source_namespace", source_namespace),
            ("producer", producer), ("engine", engine),
            ("availability", availability),
            ("coordinate_system_ref", coordinate_system_ref), ("unit", unit),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                parameters.append(value)
        if fact_kinds:
            clauses.append("fact_kind IN (" + ",".join("?" for _ in fact_kinds) + ")")
            parameters.extend(fact_kinds)
        if evidence_classes:
            clauses.append(
                "evidence_class IN (" + ",".join("?" for _ in evidence_classes) + ")"
            )
            parameters.extend(evidence_classes)
        parameters.append(max(1, int(limit)))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT record_id, fact_kind, source_namespace, project_ref, drawing_ref, "
                "sheet_ref, region_ref, discipline, producer, engine, availability, "
                "coordinate_system_ref, unit, evidence_class, title FROM facts"
                + where
                + " ORDER BY fact_kind, record_id LIMIT ?",
                parameters,
            ).fetchall()
        return [_metadata(row) for row in rows]

    def search(
        self, text: str, *, project_ref: str | None = None,
        drawing_ref: str | None = None, sheet_ref: str | None = None,
        discipline: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        if not text.strip():
            return []
        with closing(self._connect()) as connection:
            mode = connection.execute(
                "SELECT value FROM metadata WHERE key='fts_mode'"
            ).fetchone()[0]
            scope_clauses: list[str] = []
            scope_values: list[str] = []
            for column, value in (
                ("project_ref", project_ref), ("drawing_ref", drawing_ref),
                ("sheet_ref", sheet_ref), ("discipline", discipline),
            ):
                if value is not None:
                    scope_clauses.append(f" AND facts.{column} = ?")
                    scope_values.append(value)
            project_clause = "".join(scope_clauses)
            parameters: list[Any]
            if mode == "fts5":
                query = (
                    "SELECT facts.record_id, facts.fact_kind, facts.source_namespace, "
                    "facts.project_ref, facts.drawing_ref, facts.sheet_ref, facts.region_ref, "
                    "facts.discipline, facts.producer, facts.engine, facts.availability, "
                    "facts.coordinate_system_ref, facts.unit, facts.evidence_class, facts.title "
                    "FROM fact_search "
                    "JOIN facts ON facts.fact_rowid=fact_search.rowid "
                    "WHERE fact_search MATCH ?" + project_clause
                    + " ORDER BY rank, facts.record_id LIMIT ?"
                )
                parameters = [_fts_phrase(text)]
            else:
                query = (
                    "SELECT facts.record_id, facts.fact_kind, facts.source_namespace, "
                    "facts.project_ref, facts.drawing_ref, facts.sheet_ref, facts.region_ref, "
                    "facts.discipline, facts.producer, facts.engine, facts.availability, "
                    "facts.coordinate_system_ref, facts.unit, facts.evidence_class, facts.title "
                    "FROM fact_search "
                    "JOIN facts ON facts.fact_rowid=fact_search.rowid "
                    "WHERE fact_search.search_text LIKE ?" + project_clause
                    + " ORDER BY facts.record_id LIMIT ?"
                )
                parameters = [f"%{text}%"]
            parameters.extend(scope_values)
            parameters.append(max(1, int(limit)))
            rows = connection.execute(query, parameters).fetchall()
        return [_metadata(row) for row in rows]

    def in_bbox(
        self,
        bbox: Sequence[float],
        *,
        project_ref: str | None = None,
        coordinate_system_ref: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        query_box = _normalize_bbox(bbox)
        clauses = [
            "fact_bounds.max_x >= ?", "fact_bounds.min_x <= ?",
            "fact_bounds.max_y >= ?", "fact_bounds.min_y <= ?",
            "fact_bounds.max_z >= ?", "fact_bounds.min_z <= ?",
        ]
        min_x, min_y, min_z, max_x, max_y, max_z = query_box
        parameters: list[Any] = [min_x, max_x, min_y, max_y, min_z, max_z]
        if project_ref:
            clauses.append("facts.project_ref = ?")
            parameters.append(project_ref)
        if coordinate_system_ref:
            clauses.append("facts.coordinate_system_ref = ?")
            parameters.append(coordinate_system_ref)
        parameters.append(max(1, int(limit)))
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """SELECT facts.record_id, facts.fact_kind, facts.source_namespace,
                          facts.project_ref, facts.drawing_ref, facts.sheet_ref,
                          facts.region_ref, facts.discipline, facts.producer, facts.engine,
                          facts.availability, facts.coordinate_system_ref, facts.unit,
                          facts.evidence_class, facts.title
                   FROM fact_bounds JOIN facts USING(fact_rowid)
                   WHERE """ + " AND ".join(clauses)
                + " ORDER BY facts.record_id LIMIT ?",
                parameters,
            ).fetchall()
        return [_metadata(row) for row in rows]

    def retrieve_relevant(
        self,
        goal: str,
        *,
        required_evidence: Sequence[str] = (),
        skill_hints: Sequence[str] = (),
        project_ref: str | None = None,
        drawing_ref: str | None = None,
        sheet_ref: str | None = None,
        region_ref: str | None = None,
        discipline: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return deterministic, goal-ranked facts instead of arbitrary first-N rows."""

        evidence_classes = _required_evidence_classes(required_evidence)
        candidates: dict[str, dict[str, Any]] = {}
        scores: Counter[str] = Counter()
        reasons: dict[str, set[str]] = defaultdict(set)

        scoped = self.query(
            project_ref=project_ref, drawing_ref=drawing_ref, sheet_ref=sheet_ref,
            region_ref=region_ref, discipline=discipline,
            evidence_classes=tuple(sorted(evidence_classes)),
            limit=max(500, int(limit) * 20),
        ) if evidence_classes else []
        for item in scoped:
            reference = str(item["record_id"])
            candidates[reference] = item
            scores[reference] += 40
            reasons[reference].add(f"required_evidence:{item['evidence_class']}")

        phrases = [(goal, 100, "goal")]
        phrases.extend((hint, 15, "skill") for hint in skill_hints if str(hint).strip())
        tokens = sorted(set(_query_tokens(" ".join([goal, *map(str, skill_hints)]))))
        phrases.extend((token, 25, "token") for token in tokens)
        for phrase, weight, reason in phrases:
            if not str(phrase).strip():
                continue
            for item in self.search(
                str(phrase), project_ref=project_ref, drawing_ref=drawing_ref,
                sheet_ref=sheet_ref, discipline=discipline,
                limit=max(100, int(limit) * 10),
            ):
                if region_ref is not None and item.get("region_ref") != region_ref:
                    continue
                if evidence_classes and item.get("evidence_class") not in evidence_classes:
                    continue
                reference = str(item["record_id"])
                candidates[reference] = item
                scores[reference] += weight
                reasons[reference].add(f"{reason}:{phrase}")

        ranked = []
        for reference, item in candidates.items():
            ranked.append({
                **item,
                "relevance_score": scores[reference],
                "relevance_reasons": sorted(reasons[reference]),
            })
        ranked.sort(
            key=lambda item: (
                -int(item["relevance_score"]), str(item["fact_kind"]), str(item["record_id"])
            )
        )
        return ranked[: max(1, int(limit))]

    def neighbors(
        self, reference: str, *, relation_type: str | None = None, limit: int = 100
    ) -> list[dict[str, str]]:
        type_clause = " AND relation_type = ?" if relation_type else ""
        parameters: list[Any] = [reference, reference]
        if relation_type:
            parameters.append(relation_type)
        parameters.append(max(1, int(limit)))
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """SELECT source_record_id, relation_type, target_ref FROM relations
                   WHERE (source_record_id = ? OR target_ref = ?)"""
                + type_clause + " ORDER BY relation_type, source_record_id, target_ref LIMIT ?",
                parameters,
            ).fetchall()
        return [
            {
                "source_ref": row[0], "relation_type": row[1], "target_ref": row[2],
                "direction": "outgoing" if row[0] == reference else "incoming",
            }
            for row in rows
        ]

    def fts_mode(self) -> str:
        with closing(self._connect()) as connection:
            return str(connection.execute(
                "SELECT value FROM metadata WHERE key='fts_mode'"
            ).fetchone()[0])

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path)
        connection.execute("PRAGMA query_only=ON")
        return connection

    def _read_locator(
        self,
        row: Sequence[Any],
        stream: Any | None = None,
    ) -> dict[str, Any]:
        handle = stream
        owned = False
        if handle is None:
            resource = (self.database_path.parent / str(row[0])).resolve()
            handle = resource.open("rb")
            owned = True
        try:
            handle.seek(int(row[1]))
            payload = handle.read(int(row[2]))
        finally:
            if owned:
                handle.close()
        record = json.loads(payload)
        verify_content_hash(record)
        return record


def _create_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
        CREATE TABLE resources(resource_id INTEGER PRIMARY KEY, relative_path TEXT NOT NULL UNIQUE);
        CREATE TABLE facts(
            fact_rowid INTEGER PRIMARY KEY, record_id TEXT NOT NULL UNIQUE,
            stable_key TEXT NOT NULL, revision INTEGER NOT NULL,
            resource_id INTEGER NOT NULL REFERENCES resources(resource_id),
            byte_offset INTEGER NOT NULL, byte_length INTEGER NOT NULL,
            content_hash TEXT NOT NULL, project_ref TEXT NOT NULL,
            drawing_ref TEXT, sheet_ref TEXT, region_ref TEXT, discipline TEXT,
            fact_kind TEXT NOT NULL, source_namespace TEXT NOT NULL,
            producer TEXT NOT NULL, origin TEXT NOT NULL, status TEXT NOT NULL,
            availability TEXT NOT NULL, coordinate_system_ref TEXT, unit TEXT,
            source_revision_hash TEXT NOT NULL, legacy_id TEXT,
            engine TEXT NOT NULL, evidence_class TEXT NOT NULL, title TEXT
        );
        CREATE INDEX facts_by_scope ON facts(project_ref, sheet_ref, region_ref);
        CREATE INDEX facts_by_kind ON facts(fact_kind, source_namespace);
        CREATE INDEX facts_by_source ON facts(producer, source_revision_hash);
        CREATE INDEX facts_by_engine ON facts(engine, availability);
        CREATE INDEX facts_by_evidence ON facts(evidence_class, discipline);
        CREATE TABLE relations(
            source_record_id TEXT NOT NULL, relation_type TEXT NOT NULL,
            target_ref TEXT NOT NULL,
            PRIMARY KEY(source_record_id, relation_type, target_ref)
        ) WITHOUT ROWID;
        CREATE INDEX relations_by_target ON relations(target_ref, relation_type);
        CREATE VIRTUAL TABLE fact_bounds USING rtree(
            fact_rowid, min_x, max_x, min_y, max_y, min_z, max_z
        );
        """
    )


def _create_search(connection: sqlite3.Connection) -> str:
    try:
        connection.execute(
            "CREATE VIRTUAL TABLE fact_search USING fts5(record_id UNINDEXED, search_text)"
        )
        return "fts5"
    except sqlite3.OperationalError:
        connection.execute(
            "CREATE TABLE fact_search(rowid INTEGER PRIMARY KEY, record_id TEXT NOT NULL, search_text TEXT NOT NULL)"
        )
        connection.execute("CREATE INDEX fact_search_by_record ON fact_search(record_id)")
        return "like-fallback"


def _metadata(row: Sequence[Any]) -> dict[str, Any]:
    keys = (
        "record_id", "fact_kind", "source_namespace", "project_ref", "drawing_ref",
        "sheet_ref", "region_ref", "discipline", "producer", "engine",
        "availability", "coordinate_system_ref", "unit", "evidence_class", "title",
    )
    return dict(zip(keys, row))


def _index_fields(
    record: Mapping[str, Any]
) -> tuple[str, str, Mapping[str, Any]]:
    if record.get("record_type") == "GroundFact":
        value = record.get("value") if isinstance(record.get("value"), Mapping) else {}
        return (
            str(record.get("fact_kind") or "ground_fact"),
            str(value.get("namespace") or "ground"),
            value,
        )
    if record.get("record_type") == "DeterministicDerivation":
        result = record.get("result")
        value = result if isinstance(result, Mapping) else {"result": result}
        return (
            f"deterministic:{record.get('operation') or 'derivation'}",
            "deterministic-derivation",
            value,
        )
    raise ValueError(f"GroundIndex does not support record_type {record.get('record_type')!r}")


def _relations(record: Mapping[str, Any]) -> Iterable[tuple[str, str]]:
    for key in ("input_refs", "evidence_refs"):
        for reference in record.get(key) or ():
            yield key.removesuffix("s"), str(reference)
    value = record.get("value")
    lineage = value.get("legacy_lineage") if isinstance(value, Mapping) else None
    if isinstance(lineage, Mapping):
        for reference in lineage.get("missing_source_refs") or ():
            yield "unresolved_legacy_ref", str(reference)


def _title(record: Mapping[str, Any]) -> str | None:
    value = record.get("value")
    payload = value.get("payload") if isinstance(value, Mapping) else None
    if not isinstance(payload, Mapping):
        return None
    for key in ("title", "name", "drawing_number", "text", "value", "label", "mark"):
        found = payload.get(key)
        if isinstance(found, (str, int, float)) and str(found).strip():
            return str(found)[:500]
    levels = payload.get("levels")
    if isinstance(levels, Mapping):
        found = levels.get("level_0")
        if isinstance(found, (str, int, float)) and str(found).strip():
            return str(found)[:500]
    return None


def _evidence_class(
    record: Mapping[str, Any], fact_kind: str, value: Mapping[str, Any]
) -> str:
    payload = value.get("payload") if isinstance(value.get("payload"), Mapping) else {}
    levels = payload.get("levels") if isinstance(payload.get("levels"), Mapping) else {}
    dataset = str(value.get("dataset") or "").lower()
    kind_text = " ".join(
        str(item or "").lower()
        for item in (
            fact_kind, dataset, payload.get("dxf"), payload.get("dxf_type"),
            payload.get("class"), payload.get("kind"), payload.get("record_kind"),
            payload.get("summary_scope"), levels.get("level_1"),
        )
    )
    if "geometr" in dataset:
        return "geometry"
    if "occurrence" in dataset or "transform" in dataset or "coordinate_frame" in dataset:
        return "spatial"
    if any(token in kind_text for token in ("text", "mtext", "annotation")):
        return "text"
    if "dimension" in kind_text:
        return "dimension"
    if any(token in kind_text for token in ("table", "schedule", "cell")):
        return "table"
    if any(token in kind_text for token in ("axis", "grid")):
        return "axis"
    if any(token in kind_text for token in ("geometr", "line", "polyline", "arc", "circle", "hatch")):
        return "geometry"
    if any(token in kind_text for token in ("occurrence", "transform", "coordinate_frame")):
        return "spatial"
    if any(token in kind_text for token in ("sheet", "drawing", "document", "region")):
        return "document"
    if record.get("record_type") == "DeterministicDerivation":
        return "derivation"
    return "other"


def _required_evidence_classes(values: Sequence[str]) -> set[str]:
    classes: set[str] = set()
    for value in values:
        normalized = str(value).strip().lower()
        if any(token in normalized for token in ("text", "mark", "label", "verbatim")):
            classes.add("text")
        elif any(token in normalized for token in ("dimension", "measurement")):
            classes.add("dimension")
        elif any(token in normalized for token in ("table", "schedule", "cell")):
            classes.add("table")
        elif any(token in normalized for token in ("axis", "grid")):
            classes.add("axis")
        elif any(token in normalized for token in ("geometry", "outline", "bbox", "point")):
            classes.add("geometry")
        elif any(token in normalized for token in ("occurrence", "spatial", "placement")):
            classes.add("spatial")
        elif any(token in normalized for token in ("sheet", "drawing", "document", "region")):
            classes.add("document")
        elif normalized:
            classes.add(normalized)
    return classes


def _query_tokens(value: str) -> tuple[str, ...]:
    return tuple(
        token
        for token in re.findall(r"[A-Za-z0-9_\-]+|[\u4e00-\u9fff]{2,}", value)
        if len(token) >= 2
    )


def _search_text(record: Mapping[str, Any]) -> str:
    strings: list[str] = [str(record.get("fact_kind") or "")]

    def visit(value: Any, depth: int = 0) -> None:
        if depth > 5 or sum(map(len, strings)) > 12000:
            return
        if isinstance(value, str) and value.strip():
            strings.append(value[:2000])
        elif isinstance(value, Mapping):
            for key, item in sorted(value.items()):
                if not any(
                    token in str(key).lower()
                    for token in ("image", "media", "thumbnail", "preview", "raster")
                ):
                    visit(item, depth + 1)
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            for item in value[:100]:
                visit(item, depth + 1)

    visit(record.get("value"))
    visit(record.get("result"))
    return " ".join(strings)[:16000]


def _fts_phrase(text: str) -> str:
    return '"' + text.replace('"', '""') + '"'


def _find_bbox(value: Any) -> tuple[float, float, float, float, float, float] | None:
    if not isinstance(value, Mapping):
        return None
    for key in ("bbox", "bounds", "extents", "scope_bbox"):
        candidate = value.get(key)
        try:
            if isinstance(candidate, Sequence) and not isinstance(candidate, (str, bytes)):
                return _normalize_bbox(candidate)
        except (TypeError, ValueError):
            pass
    for key in ("payload", "geometry", "placement", "value"):
        nested = value.get(key)
        found = _find_bbox(nested)
        if found is not None:
            return found
    return None


def _normalize_bbox(values: Sequence[Any]) -> tuple[float, float, float, float, float, float]:
    numbers = [float(value) for value in values]
    if len(numbers) == 4:
        min_x, min_y, max_x, max_y = numbers
        min_z = max_z = 0.0
    elif len(numbers) == 6:
        min_x, min_y, min_z, max_x, max_y, max_z = numbers
    else:
        raise ValueError("bbox must contain 4 or 6 numbers")
    if min_x > max_x or min_y > max_y or min_z > max_z:
        raise ValueError("bbox minima must not exceed maxima")
    return min_x, min_y, min_z, max_x, max_y, max_z


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the vNext Ground SQLite read model")
    parser.add_argument("ground_jsonl", type=Path)
    parser.add_argument("database", type=Path)
    args = parser.parse_args(argv)
    print(json.dumps(build_ground_index(args.ground_jsonl, args.database), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
