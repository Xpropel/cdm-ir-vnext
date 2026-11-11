"""A locator-only SQLite index over the canonical Ground JSONL stream."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import itertools
import json
import os
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from cdm_ir.kernel.contracts import verify_content_hash


SCHEMA_VERSION = "1.1.0"
PAYLOAD_POLICY = "canonical_jsonl_locator_only"
# How much of the stream the index covers, and the SHA-256 of exactly those bytes.
INDEXED_BYTES_KEY = "ground_indexed_bytes"
INDEXED_SHA256_KEY = "ground_indexed_sha256"
DRAWING_REF_PREFIX = "drawing:"
_FACT_COLUMNS = (
    "record_id", "fact_kind", "source_namespace", "project_ref", "drawing_ref",
    "sheet_ref", "region_ref", "discipline", "producer", "engine",
    "availability", "coordinate_system_ref", "unit", "evidence_class", "title",
)
_ATTRIBUTION_BATCH_MAX = 1000
_ASCII_ALNUM = re.compile(r"[0-9A-Za-z]")
_HEX_RUN = re.compile(r"[0-9A-Fa-f]+")


def drawing_key(value: Any) -> str | None:
    """The bare drawing id in ``drawing:<id>`` or ``<id>``; None when there is none.

    Scopes are written ``drawing:<id>`` (``canonical_drawing_ref``) but Ground
    also holds facts scoped with the bare id, so drawings are compared by this.
    The text is NFKC-folded first (``6／33`` is ``6/33``) and the prefix may be
    in any case.
    """

    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    text = unicodedata.normalize("NFKC", str(value)).strip()
    if text[:len(DRAWING_REF_PREFIX)].casefold() == DRAWING_REF_PREFIX:
        text = text[len(DRAWING_REF_PREFIX):].strip()
    return text or None


def canonical_drawing_ref(value: Any) -> str | None:
    key = drawing_key(value)
    return f"{DRAWING_REF_PREFIX}{key}" if key else None


def fact_drawing_key(record: Mapping[str, Any]) -> str | None:
    """The drawing a Ground fact is on: the one its value names, else its scope's.

    Value first because extractors run from a session stamp that session's
    drawing on facts read off other drawings; the value keeps the drawing the
    evidence came from.
    """

    value = record.get("value") if isinstance(record.get("value"), Mapping) else {}
    payload = value.get("payload") if isinstance(value.get("payload"), Mapping) else {}
    scope = record.get("scope") if isinstance(record.get("scope"), Mapping) else {}
    for raw in (value.get("drawing_id"), payload.get("drawing_id"), scope.get("drawing_ref")):
        key = drawing_key(raw)
        if key:
            return key
    return None


def build_ground_index(
    ground_jsonl: str | Path,
    database_path: str | Path,
) -> dict[str, Any]:
    ground, database = _resolve_paths(ground_jsonl, database_path)
    with _builder_lock(database):
        return _rebuild(ground, database, _stream_boundary(ground))


def update_ground_index(
    ground_jsonl: str | Path,
    database_path: str | Path,
    *,
    rebuild: bool = True,
) -> dict[str, Any]:
    """Index only the records appended since the index was last built or updated.

    Valid only while the stream still starts with exactly the bytes the index
    covers (checked against the stored SHA-256); a missing or older index, a
    schema/policy/resource change, or a shrunk or rewritten stream falls back
    to the full rebuild. With ``rebuild=False`` that rebuild is not run: the
    index is left as it is and the mode is ``rebuild_required``. The tail is
    inserted in one transaction, so readers see all of the appended facts or
    none of them.
    """

    ground, database = _resolve_paths(ground_jsonl, database_path)
    with _builder_lock(database):
        end = _stream_boundary(ground)
        if database.is_file():
            summary = _append_to_index(ground, database, end)
            if summary is not None:
                return summary
        if not rebuild:
            return {"mode": "rebuild_required", "indexed_facts": 0}
        summary = _rebuild(ground, database, end)
        return {**summary, "mode": "full", "indexed_facts": summary["facts"]}


def indexed_ground_bytes(database_path: str | Path) -> int | None:
    """How many leading bytes of the Ground stream the index covers; None when it cannot tell."""

    database = Path(database_path).expanduser().resolve()
    if not database.is_file():
        return None
    try:
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
            row = connection.execute(
                "SELECT value FROM metadata WHERE key = ?", (INDEXED_BYTES_KEY,)
            ).fetchone()
    except sqlite3.Error:
        return None
    try:
        return int(row[0]) if row is not None else None
    except (TypeError, ValueError):
        return None


def _resolve_paths(
    ground_jsonl: str | Path, database_path: str | Path
) -> tuple[Path, Path]:
    ground = Path(ground_jsonl).expanduser().resolve()
    database = Path(database_path).expanduser().resolve()
    if not ground.is_file():
        raise FileNotFoundError(ground)
    database.parent.mkdir(parents=True, exist_ok=True)
    return ground, database


@contextmanager
def _builder_lock(database: Path) -> Iterator[None]:
    """One index builder per database at a time, across threads and processes.

    Full rebuilds share one temporary path, and an update racing a rebuild
    could commit to the database file the rebuild is about to replace.
    """

    descriptor = os.open(
        database.with_name(database.name + ".lock"), os.O_CREAT | os.O_RDWR, 0o644
    )
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def _stream_boundary(ground: Path) -> int:
    """Stream size between appends: appenders hold LOCK_EX while they write."""

    with ground.open("rb") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
        return os.fstat(stream.fileno()).st_size


def _rebuild(ground: Path, database: Path, end: int) -> dict[str, Any]:
    temporary = database.with_name(database.name + ".tmp")
    if temporary.exists():
        temporary.unlink()
    connection = sqlite3.connect(temporary)
    try:
        summary = _populate_ground_index(connection, ground, database, end)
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
    connection: sqlite3.Connection, ground: Path, database: Path, end: int
) -> dict[str, Any]:
    connection.execute("PRAGMA foreign_keys=ON")
    _create_schema(connection)
    fts_mode = _create_search(connection)
    resource_path = os.path.relpath(ground, database.parent)
    connection.execute(
        "INSERT INTO resources(resource_id, relative_path) VALUES(1, ?)",
        (resource_path,),
    )
    digest = hashlib.sha256()
    fact_count, relation_count, spatial_count = _index_stream(
        connection, ground, 0, end, digest
    )
    connection.executemany(
        "INSERT INTO metadata(key, value) VALUES(?, ?)",
        (
            ("schema_version", SCHEMA_VERSION),
            ("fts_mode", fts_mode),
            ("payload_policy", PAYLOAD_POLICY),
            (INDEXED_BYTES_KEY, str(end)),
            (INDEXED_SHA256_KEY, digest.hexdigest()),
        ),
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "facts": fact_count,
        "relations": relation_count,
        "spatial_entries": spatial_count,
        "fts_mode": fts_mode,
        "payload_policy": PAYLOAD_POLICY,
        "ground_resource": resource_path,
    }


def _append_to_index(ground: Path, database: Path, end: int) -> dict[str, Any] | None:
    """Insert ground[indexed:end) into the live index; None when it must be rebuilt."""

    connection = sqlite3.connect(database, isolation_level=None, timeout=60.0)
    try:
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("BEGIN IMMEDIATE")
            prefix = _indexed_prefix(connection, ground, database, end)
        except sqlite3.DatabaseError:
            prefix = None
        if prefix is None:
            return None
        try:
            start, digest, fts_mode = prefix
            fact_count = 0
            if start < end:
                fact_count = _index_stream(connection, ground, start, end, digest)[0]
                connection.executemany(
                    "UPDATE metadata SET value = ? WHERE key = ?",
                    ((str(end), INDEXED_BYTES_KEY), (digest.hexdigest(), INDEXED_SHA256_KEY)),
                )
            totals = [
                int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                for table in ("facts", "relations", "fact_bounds")
            ]
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
    finally:
        connection.close()
    return {
        "schema_version": SCHEMA_VERSION,
        "facts": totals[0],
        "relations": totals[1],
        "spatial_entries": totals[2],
        "fts_mode": fts_mode,
        "payload_policy": PAYLOAD_POLICY,
        "ground_resource": os.path.relpath(ground, database.parent),
        "mode": "incremental" if start < end else "current",
        "indexed_facts": fact_count,
    }


def _indexed_prefix(
    connection: sqlite3.Connection, ground: Path, database: Path, end: int
) -> tuple[int, Any, str] | None:
    """(covered bytes, running SHA-256 of them, fts_mode) if the index can be extended."""

    metadata = dict(connection.execute("SELECT key, value FROM metadata").fetchall())
    resources = connection.execute(
        "SELECT resource_id, relative_path FROM resources"
    ).fetchall()
    if (
        metadata.get("schema_version") != SCHEMA_VERSION
        or metadata.get("payload_policy") != PAYLOAD_POLICY
        or metadata.get("fts_mode") not in ("fts5", "like-fallback")
        or resources != [(1, os.path.relpath(ground, database.parent))]
    ):
        return None
    try:
        start = int(metadata[INDEXED_BYTES_KEY])
        expected = str(metadata[INDEXED_SHA256_KEY])
    except (KeyError, ValueError):
        return None
    if not 0 <= start <= end:
        return None
    digest = hashlib.sha256()
    with ground.open("rb") as stream:
        remaining = start
        while remaining:
            chunk = stream.read(min(remaining, 1 << 20))
            if not chunk:
                return None
            digest.update(chunk)
            remaining -= len(chunk)
    if digest.hexdigest() != expected:
        return None
    return start, digest, str(metadata["fts_mode"])


def _index_stream(
    connection: sqlite3.Connection, ground: Path, start: int, end: int, digest: Any
) -> tuple[int, int, int]:
    """Index the records in ground[start:end), feeding every byte read to ``digest``."""

    fact_count = relation_count = spatial_count = 0
    with ground.open("rb") as stream:
        stream.seek(start)
        offset = start
        while offset < end:
            line = stream.readline(end - offset)
            if not line:
                raise RuntimeError(f"Ground stream shrank while indexing: {ground}")
            digest.update(line)
            line_offset = offset
            offset += len(line)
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
                    line_offset, len(line), record["content_hash"], scope.get("project_ref"),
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
    return fact_count, relation_count, spatial_count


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

    def latest_record_ids(self, stable_keys: Sequence[str]) -> dict[str, str]:
        """Record id of the highest revision of each stable key; unknown keys are left out.

        Record ids are ``<stable_key>@<revision>`` (``kernel.contracts.revision_id``),
        so each key is one range search on the ``record_id`` unique index.
        """

        keys = list(dict.fromkeys(str(item) for item in stable_keys if str(item or "").strip()))
        found: dict[str, str] = {}
        if not keys:
            return found
        with closing(self._connect()) as connection:
            for key in keys:
                row = connection.execute(
                    """SELECT record_id FROM facts
                       WHERE record_id >= ? AND record_id < ? AND stable_key = ?
                       ORDER BY revision DESC LIMIT 1""",
                    (key + "@", key + "A", key),
                ).fetchone()
                if row is not None:
                    found[key] = str(row[0])
        return found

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
        drawing: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Facts matching every given filter; ``drawing_ref`` and ``drawing`` as in ``search``."""

        clauses: list[str] = []
        parameters: list[Any] = []
        for column, value in (
            ("project_ref", project_ref), ("sheet_ref", sheet_ref),
            ("region_ref", region_ref),
            ("discipline", discipline), ("source_namespace", source_namespace),
            ("producer", producer), ("engine", engine),
            ("availability", availability),
            ("coordinate_system_ref", coordinate_system_ref), ("unit", unit),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                parameters.append(value)
        _drawing_clauses(clauses, parameters, "drawing_ref", drawing_ref, drawing)
        if fact_kinds:
            clauses.append("fact_kind IN (" + ",".join("?" for _ in fact_kinds) + ")")
            parameters.extend(fact_kinds)
        if evidence_classes:
            clauses.append(
                "evidence_class IN (" + ",".join("?" for _ in evidence_classes) + ")"
            )
            parameters.extend(evidence_classes)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        query = (
            "SELECT " + ", ".join(_FACT_COLUMNS) + " FROM facts"
            + where + " ORDER BY fact_kind, record_id"
        )
        cap = max(1, int(limit))
        with closing(self._connect()) as connection:
            if drawing is None:
                rows = connection.execute(query + " LIMIT ?", [*parameters, cap]).fetchall()
                return [_metadata(row) for row in rows]
            matches = (_metadata(row) for row in connection.execute(query, parameters))
            return self._on_drawing(matches, drawing, cap)

    def search(
        self, text: str, *, project_ref: str | None = None,
        drawing_ref: str | None = None, sheet_ref: str | None = None,
        discipline: str | None = None, drawing: str | None = None,
        substring: bool = False, limit: int = 20
    ) -> list[dict[str, Any]]:
        """Facts whose text matches ``text``, best first.

        ``drawing_ref`` is the stored scope string, compared as is. ``drawing``
        keeps the facts on that drawing (``fact_drawing_key``) however either
        side spells it, and also finds unscoped facts whose value names it; a
        fact scoped to another drawing is not looked at even if its value names
        this one.
        ``substring`` follows the token matches with facts holding ``text``
        inside a longer token: the tokenizer keeps a CJK run together with the
        letters and digits glued to it, so ``抗渗`` alone misses ``抗渗等级P6``.
        A hit is rejected where the text ends in an ASCII digit and a digit
        follows, or ends in a letter and a letter follows; likewise at its
        start. So ``KZ-1`` does not find ``KZ-10`` and ``Z-1`` does not find
        ``KZ-1``, while ``KL`` finds ``KL2(1)`` and ``C35`` finds ``C35P6``.
        Nor is a hit one that is glued into a run of hex digits, so ``C35``
        does not find the CAD handle ``B4C35``.
        """

        if not text.strip():
            return []
        clauses: list[str] = []
        values: list[Any] = []
        for column, value in (
            ("project_ref", project_ref), ("sheet_ref", sheet_ref), ("discipline", discipline),
        ):
            if value is not None:
                clauses.append(f"facts.{column} = ?")
                values.append(value)
        _drawing_clauses(clauses, values, "facts.drawing_ref", drawing_ref, drawing)
        where = "".join(f" AND {clause}" for clause in clauses)
        columns = "SELECT " + ", ".join(f"facts.{column}" for column in _FACT_COLUMNS)
        source = " FROM fact_search JOIN facts ON facts.fact_rowid=fact_search.rowid"
        cap = max(1, int(limit))
        with closing(self._connect()) as connection:
            mode = connection.execute(
                "SELECT value FROM metadata WHERE key='fts_mode'"
            ).fetchone()[0]
            parameters: list[Any]
            if mode == "fts5":
                query = (
                    columns + source + " WHERE fact_search MATCH ?" + where
                    + " ORDER BY rank, facts.record_id"
                )
                parameters = [_fts_phrase(text), *values]
            else:
                query = (
                    columns + source + " WHERE fact_search.search_text LIKE ?" + where
                    + " ORDER BY facts.record_id"
                )
                parameters = [f"%{text}%", *values]
            substring = substring and mode == "fts5"
            if drawing is None and not substring:
                rows = connection.execute(query + " LIMIT ?", [*parameters, cap]).fetchall()
                return [_metadata(row) for row in rows]
            seen: set[str] = set()
            matches: Iterator[dict[str, Any]] = _remember(
                (_metadata(row) for row in connection.execute(query, parameters)), seen,
            )
            if substring:
                matches = itertools.chain(
                    matches,
                    _substring_matches(connection, text.strip(), columns, source, where, values, seen),
                )
            if drawing is None:
                return list(itertools.islice(matches, cap))
            return self._on_drawing(matches, drawing, cap)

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

    def _on_drawing(
        self, rows: Iterator[dict[str, Any]], drawing: Any, limit: int
    ) -> list[dict[str, Any]]:
        """The first ``limit`` rows whose fact is on ``drawing``, read in growing batches."""

        key = drawing_key(drawing)
        kept: list[dict[str, Any]] = []
        size = limit
        while key is not None and len(kept) < limit:
            batch = list(itertools.islice(rows, size))
            if not batch:
                break
            records = self.get_many([str(row["record_id"]) for row in batch])
            kept.extend(
                row for row, record in zip(batch, records)
                if record is not None and fact_drawing_key(record) == key
            )
            size = min(size * 2, _ATTRIBUTION_BATCH_MAX)
        return kept[:limit]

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
    return dict(zip(_FACT_COLUMNS, row))


def _drawing_clauses(
    clauses: list[str], parameters: list[Any], column: str,
    drawing_ref: Any, drawing: Any,
) -> None:
    """``drawing_ref``: the column holds exactly that string. ``drawing``: the fact may be
    on it -- the column names it in either spelling or is empty; ``GroundIndex._on_drawing``
    settles which."""

    if drawing_ref is not None:
        clauses.append(f"{column} = ?")
        parameters.append(drawing_ref)
    if drawing is not None:
        key = drawing_key(drawing) or str(drawing)
        clauses.append(f"({column} IN (?, ?) OR {column} IS NULL)")
        parameters.extend((key, f"{DRAWING_REF_PREFIX}{key}"))


def _remember(rows: Iterable[dict[str, Any]], seen: set[str]) -> Iterator[dict[str, Any]]:
    for row in rows:
        seen.add(str(row["record_id"]))
        yield row


def _substring_matches(
    connection: sqlite3.Connection, text: str, columns: str, source: str,
    where: str, values: Sequence[Any], seen: set[str],
) -> Iterator[dict[str, Any]]:
    """Facts not in ``seen`` whose search text holds ``text`` (see ``GroundIndex.search``)."""

    head, tail = _same_class(text[:1]), _same_class(text[-1:])
    pattern = re.compile(
        (f"(?<![{head}])" if head else "") + re.escape(text) + (f"(?![{tail}])" if tail else ""),
        re.IGNORECASE,
    )
    escaped = re.sub(r"([\\%_])", r"\\\1", text)
    rows = connection.execute(
        columns + ", fact_search.search_text" + source
        + " WHERE fact_search.search_text LIKE ? ESCAPE '\\'" + where
        + " ORDER BY facts.record_id",
        [f"%{escaped}%", *values],
    )
    for row in rows:
        if str(row[0]) not in seen and _found(pattern, str(row[-1] or "")):
            yield _metadata(row[:-1])


def _same_class(char: str) -> str:
    """Regex class of ``char`` when it is an ASCII digit or letter, else ''."""

    if "0" <= char <= "9":
        return "0-9"
    if char.isascii() and char.isalpha():
        return "A-Za-z"
    return ""


def _found(pattern: re.Pattern[str], text: str) -> bool:
    """Whether ``pattern`` matches ``text`` other than glued into a run of hex digits.

    Search text holds CAD handles and hashes (``B4C35``, ``17c35bc0…``) that a
    query mixing letters and digits, such as ``C35``, would otherwise land inside.
    """

    for match in pattern.finditer(text):
        start, end = match.span()
        while start and _ASCII_ALNUM.match(text, start - 1):
            start -= 1
        while _ASCII_ALNUM.match(text, end):
            end += 1
        if (start, end) == match.span() or not _HEX_RUN.fullmatch(text, start, end):
            return True
    return False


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
