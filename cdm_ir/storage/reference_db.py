"""Build a normalized SQLite reference layer over canonical JSONL packages."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


SCHEMA_VERSION = "0.4.0"
LAYER_DIRECTORIES: tuple[tuple[str, str], ...] = (
    ("contract", "contracts"),
    ("L0", "artifacts"),
    ("L1_libredwg", "source"),
    ("L1_objectarx", "source-objectarx"),
    ("L1_registry", "source-registry"),
    ("L2_documents", "documents"),
    ("L2_evidence_index", "evidence"),
    ("L3_L4", "spatial-observations"),
    ("L5", "assertion-resolution"),
    ("L5", "assertions"),
    ("L6", "building-model"),
    ("L7", "geometry"),
    ("L8", "context"),
    ("indexes", "indexes"),
)
DOCUMENT_DUPLICATE_OUTPUTS = frozenset(
    {"regions", "tables", "annotations", "drawing_references"}
)
INDEX_SPECIAL_OUTPUTS = frozenset(
    {"property_index", "spatial_index", "reference_chunks", "relation_graph"}
)
OUTPUT_OBJECT_TYPES: Mapping[str, str] = {
    "card_terms": "CardTermIndex",
    "coordinate_frames": "CoordinateFrame",
    "observations": "Observation",
    "source_records": "SourceRecord",
}
OUTPUT_ID_KEYS: Mapping[str, str] = {
    "block_summaries": "summary_id",
    "coordinate_frames": "coordinate_frame_id",
    "layer_summaries": "summary_id",
    "region_summaries": "region_summary_id",
    "source_memberships": "source_membership_id",
    "source_readiness": "source_readiness_id",
    "source_readiness_chunks": "source_readiness_chunk_id",
    "source_records": "source_record_id",
    "source_registry": "source_registry_object_id",
}
ID_KEYS: tuple[str, ...] = (
    "object_id",
    "artifact_id",
    "raw_export_id",
    "source_record_id",
    "source_object_id",
    "source_registry_object_id",
    "source_membership_id",
    "source_readiness_id",
    "source_readiness_chunk_id",
    "fusion_relation_id",
    "source_graph_relation_id",
    "graph_edge_id",
    "drawing_set_id",
    "drawing_directory_id",
    "declared_sheet_id",
    "title_block_template_id",
    "title_block_id",
    "sheet_id",
    "view_id",
    "sheet_context_id",
    "region_id",
    "table_id",
    "table_cell_id",
    "annotation_id",
    "drawing_reference_id",
    "sheet_evidence_id",
    "table_observation_id",
    "field_observation_id",
    "observation_id",
    "assignment_id",
    "candidate_group_id",
    "candidate_id",
    "rule_candidate_id",
    "spatial_object_id",
    "grid_system_id",
    "grid_axis_id",
    "grid_intersection_id",
    "coordinate_frame_id",
    "placement_id",
    "evidence_id",
    "assertion_id",
    "conflict_id",
    "resolution_candidate_id",
    "derivation_run_id",
    "decision_id",
    "decision_application_id",
    "assertion_adoption_id",
    "property_selection_id",
    "column_type_id",
    "column_run_id",
    "column_design_segment_id",
    "pile_type_id",
    "pile_instance_id",
    "pile_cap_type_id",
    "pile_cap_instance_id",
    "profile_id",
    "parametric_geometry_id",
    "building_dsl_operation_id",
    "operation_id",
    "geometry_artifact_id",
    "binding_id",
    "card_id",
    "query_plan_id",
    "context_pack_id",
    "summary_id",
    "region_summary_id",
    "property_index_id",
    "spatial_index_id",
    "reference_chunk_id",
    "artifact_revision_id",
)


def build_reference_database(
    project_root: str | Path,
    output_dir: str | Path,
) -> dict[str, Any]:
    """Build integer-linked indexes while keeping canonical payloads in JSONL."""

    root = Path(project_root).expanduser().resolve()
    destination = Path(output_dir).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)
    database_path = destination / "project.sqlite"
    temporary_path = destination / "project.sqlite.tmp"
    if temporary_path.exists():
        temporary_path.unlink()

    connection = sqlite3.connect(temporary_path)
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA journal_mode=DELETE")
    connection.execute("PRAGMA synchronous=NORMAL")
    connection.execute("PRAGMA temp_store=MEMORY")
    _create_schema(connection)

    term_cache: dict[tuple[str, str], int] = {}
    resource_cache: dict[str, int] = {}
    object_key_cache: dict[str, int] = {}
    object_counts: Counter[str] = Counter()
    indexed_files: list[str] = []
    object_locator_count = 0
    normalized_membership_count = 0
    alternate_locator_count = 0

    for layer, directory_name in LAYER_DIRECTORIES:
        directory = root / directory_name
        manifest_path = directory / "manifest.json"
        if not manifest_path.is_file():
            continue
        manifest = _read_json(manifest_path)
        for output_name, relative_path in _jsonl_outputs(manifest):
            if directory_name == "documents" and output_name in DOCUMENT_DUPLICATE_OUTPUTS:
                continue
            if directory_name == "indexes" and output_name in INDEX_SPECIAL_OUTPUTS:
                continue
            if "relation" in output_name:
                continue
            path = directory / relative_path
            if not path.is_file():
                continue
            indexed_files.append(str(path.relative_to(root)))
            if directory_name == "source-registry" and output_name == "source_memberships":
                inserted = _index_source_memberships(
                    connection,
                    path,
                    root,
                    term_cache,
                    object_key_cache,
                )
                object_counts["SourceRegistryMembership"] += inserted
                normalized_membership_count += inserted
                continue

            resource_id = _resource_id(
                connection,
                resource_cache,
                str(path.relative_to(root)),
            )
            for locator, record in _located_jsonl(path, root):
                object_type = _object_type(record, output_name)
                object_id = _object_id(
                    record,
                    locator,
                    object_type=object_type,
                    output_name=output_name,
                )
                object_nid = _object_nid(
                    connection,
                    object_key_cache,
                    object_id,
                )
                cursor = connection.execute(
                    """
                    INSERT OR IGNORE INTO objects(
                        object_nid, object_type_term_id, layer_term_id,
                        resource_id, byte_offset, byte_length,
                        content_hash, status_term_id, title
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        object_nid,
                        _term_id(connection, term_cache, "object_type", object_type),
                        _term_id(connection, term_cache, "layer", layer),
                        resource_id,
                        locator["byte_offset"],
                        locator["byte_length"],
                        record.get("content_hash"),
                        _term_id(connection, term_cache, "status", _status(record)),
                        _title(record),
                    ),
                )
                if cursor.rowcount:
                    search_text = _search_text(record)
                    if search_text:
                        connection.execute(
                            "INSERT INTO object_search(object_nid, search_text) VALUES(?, ?)",
                            (object_nid, search_text),
                        )
                    object_counts[object_type] += 1
                    object_locator_count += 1
                else:
                    alternate_cursor = connection.execute(
                        """
                        INSERT OR IGNORE INTO object_alternate_locators(
                            object_nid, resource_id, byte_offset, byte_length
                        ) VALUES(?, ?, ?, ?)
                        """,
                        (
                            object_nid,
                            resource_id,
                            locator["byte_offset"],
                            locator["byte_length"],
                        ),
                    )
                    if alternate_cursor.rowcount:
                        alternate_locator_count += 1

    special_paths = (
        root / "indexes" / "relation_graph.jsonl",
        root / "indexes" / "reference_chunks.jsonl",
        root / "indexes" / "property_index.jsonl",
        root / "indexes" / "spatial_index.jsonl",
    )
    indexed_files.extend(
        str(path.relative_to(root)) for path in special_paths if path.is_file()
    )
    relation_count = _index_relations(
        connection,
        root,
        term_cache,
        object_key_cache,
    )
    chunk_count = _index_reference_chunks(
        connection,
        root,
        term_cache,
        resource_cache,
        object_key_cache,
    )
    property_count = _index_properties(
        connection,
        root,
        term_cache,
        object_key_cache,
    )
    spatial_count = _index_spatial(
        connection,
        root,
        term_cache,
        object_key_cache,
    )
    connection.execute(
        "INSERT INTO metadata(key, value) VALUES(?, ?)",
        ("schema_version", SCHEMA_VERSION),
    )
    connection.execute(
        "INSERT INTO metadata(key, value) VALUES(?, ?)",
        ("project_root", str(root)),
    )
    connection.commit()
    connection.execute("VACUUM")
    connection.close()
    temporary_path.replace(database_path)

    summary = {
        "schema_version": SCHEMA_VERSION,
        "storage_kind": "normalized_reference_sqlite",
        "database_size_bytes": database_path.stat().st_size,
        "indexed_objects": object_locator_count + normalized_membership_count,
        "object_locators": object_locator_count,
        "alternate_object_locators": alternate_locator_count,
        "normalized_source_memberships": normalized_membership_count,
        "object_types": dict(sorted(object_counts.items())),
        "object_keys": len(object_key_cache),
        "dictionary_terms": len(term_cache),
        "resources": len(resource_cache),
        "relations": relation_count,
        "property_entries": property_count,
        "spatial_entries": spatial_count,
        "reference_chunks": chunk_count,
        "indexed_jsonl_files": len(set(indexed_files)),
        "payload_policy": "canonical_jsonl_payloads_are_not_duplicated",
        "reference_policy": "repeated_paths_terms_and_graph_endpoints_use_integer_references",
    }
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "package_kind": "cdm-ir-reference-database",
        "project_root": str(root),
        "outputs": {
            "database": "project.sqlite",
            "summary": "summary.json",
        },
        "tables": {
            "resources": "canonical JSONL paths stored once",
            "terms": "repeated types, layers, statuses and relation terms",
            "object_keys": "public string ids mapped to compact integer ids",
            "objects": "integer object ids mapped to canonical JSONL byte locators",
            "object_alternate_locators": "lower-priority package locators for repeated object ids",
            "source_memberships": "normalized source registry membership records",
            "relations": "unified graph with integer source and target ids",
            "property_index": "property values mapped to reference chunks",
            "spatial_entries": "integer-linked spatial metadata",
            "spatial_rtree": "bounding-box search",
            "reference_chunks": "large reference-list locators",
            "object_search": "compact object text search",
        },
        "content_summary": summary,
    }
    _write_json(destination / "summary.json", summary)
    _write_json(destination / "manifest.json", manifest)
    return manifest


def read_indexed_object(
    database_path: str | Path,
    object_id: str,
) -> dict[str, Any] | None:
    """Resolve one public object id to its canonical or normalized record."""

    database = Path(database_path).expanduser().resolve()
    connection = sqlite3.connect(database)
    locator = connection.execute(
        """
        SELECT resources.relative_path, objects.byte_offset, objects.byte_length
        FROM object_keys
        JOIN objects USING(object_nid)
        JOIN resources USING(resource_id)
        WHERE object_keys.object_id = ?
        """,
        (object_id,),
    ).fetchone()
    project_root_row = connection.execute(
        "SELECT value FROM metadata WHERE key = 'project_root'"
    ).fetchone()
    if locator is not None and project_root_row is not None:
        connection.close()
        path = Path(project_root_row[0]) / str(locator[0])
        with path.open("rb") as stream:
            stream.seek(int(locator[1]))
            payload = stream.read(int(locator[2]))
        return json.loads(payload)

    membership = connection.execute(
        """
        SELECT schema_term.value, registry_key.object_id, engine_term.value,
               source_key.object_id, source_memberships.handle,
               reference_kind_term.value
        FROM object_keys AS membership_key
        JOIN source_memberships
          ON source_memberships.membership_nid = membership_key.object_nid
        JOIN terms AS schema_term
          ON schema_term.term_id = source_memberships.schema_term_id
        JOIN object_keys AS registry_key
          ON registry_key.object_nid = source_memberships.registry_nid
        JOIN terms AS engine_term
          ON engine_term.term_id = source_memberships.engine_term_id
        JOIN object_keys AS source_key
          ON source_key.object_nid = source_memberships.source_record_nid
        LEFT JOIN terms AS reference_kind_term
          ON reference_kind_term.term_id = source_memberships.reference_kind_term_id
        WHERE membership_key.object_id = ?
        """,
        (object_id,),
    ).fetchone()
    connection.close()
    if membership is None:
        return None
    return {
        "schema_version": membership[0],
        "object_type": "SourceRegistryMembership",
        "source_membership_id": object_id,
        "source_registry_object_id": membership[1],
        "engine": membership[2],
        "source_record_id": membership[3],
        "handle": membership[4],
        "reference_kind": membership[5],
    }


def search_indexed_objects(
    database_path: str | Path,
    text: str,
    *,
    object_types: Sequence[str] = (),
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Search compact titles and semantic text without scanning JSONL payloads."""

    connection = sqlite3.connect(Path(database_path).expanduser().resolve())
    parameters: list[Any] = [f"%{text}%"]
    type_clause = ""
    if object_types:
        placeholders = ",".join("?" for _ in object_types)
        type_clause = f" AND object_type_term.value IN ({placeholders})"
        parameters.extend(object_types)
    parameters.append(max(1, int(limit)))
    rows = connection.execute(
        f"""
        SELECT DISTINCT object_keys.object_id, object_type_term.value,
               layer_term.value, objects.title, status_term.value
        FROM object_search
        JOIN objects USING(object_nid)
        JOIN object_keys USING(object_nid)
        JOIN terms AS object_type_term
          ON object_type_term.term_id = objects.object_type_term_id
        JOIN terms AS layer_term
          ON layer_term.term_id = objects.layer_term_id
        LEFT JOIN terms AS status_term
          ON status_term.term_id = objects.status_term_id
        WHERE object_search.search_text LIKE ?{type_clause}
        ORDER BY object_type_term.value, object_keys.object_id
        LIMIT ?
        """,
        parameters,
    ).fetchall()
    connection.close()
    return [
        {
            "object_id": row[0],
            "object_type": row[1],
            "layer": row[2],
            "title": row[3],
            "status": row[4],
        }
        for row in rows
    ]


def read_indexed_relation(
    database_path: str | Path,
    relation_id: str,
) -> dict[str, Any] | None:
    """Read one normalized relation by its public id."""

    connection = sqlite3.connect(Path(database_path).expanduser().resolve())
    row = connection.execute(
        """
        SELECT relations.relation_id, relation_type_term.value,
               source_key.object_id, target_key.object_id, graph_layer_term.value
        FROM relations
        LEFT JOIN terms AS relation_type_term
          ON relation_type_term.term_id = relations.relation_type_term_id
        LEFT JOIN object_keys AS source_key
          ON source_key.object_nid = relations.source_nid
        LEFT JOIN object_keys AS target_key
          ON target_key.object_nid = relations.target_nid
        LEFT JOIN terms AS graph_layer_term
          ON graph_layer_term.term_id = relations.graph_layer_term_id
        WHERE relations.relation_id = ?
        """,
        (relation_id,),
    ).fetchone()
    connection.close()
    if row is None:
        return None
    return {
        "relation_id": row[0],
        "relation_type": row[1],
        "source_ref": row[2],
        "target_ref": row[3],
        "graph_layer": row[4],
    }


def object_neighbors(
    database_path: str | Path,
    object_id: str,
    *,
    relation_type: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Return incoming and outgoing relation references for one object."""

    connection = sqlite3.connect(Path(database_path).expanduser().resolve())
    object_row = connection.execute(
        "SELECT object_nid FROM object_keys WHERE object_id = ?",
        (object_id,),
    ).fetchone()
    if object_row is None:
        connection.close()
        return []
    object_nid = int(object_row[0])
    parameters: list[Any] = [object_nid, object_nid]
    type_clause = ""
    if relation_type:
        type_clause = " AND relation_type_term.value = ?"
        parameters.append(relation_type)
    parameters.append(max(1, int(limit)))
    rows = connection.execute(
        f"""
        SELECT relations.relation_id, relation_type_term.value,
               source_key.object_id, target_key.object_id, graph_layer_term.value
        FROM relations
        LEFT JOIN terms AS relation_type_term
          ON relation_type_term.term_id = relations.relation_type_term_id
        LEFT JOIN object_keys AS source_key
          ON source_key.object_nid = relations.source_nid
        LEFT JOIN object_keys AS target_key
          ON target_key.object_nid = relations.target_nid
        LEFT JOIN terms AS graph_layer_term
          ON graph_layer_term.term_id = relations.graph_layer_term_id
        WHERE (relations.source_nid = ? OR relations.target_nid = ?){type_clause}
        ORDER BY relation_type_term.value, relations.relation_id
        LIMIT ?
        """,
        parameters,
    ).fetchall()
    connection.close()
    return [
        {
            "relation_id": row[0],
            "relation_type": row[1],
            "source_ref": row[2],
            "target_ref": row[3],
            "graph_layer": row[4],
            "direction": "outgoing" if row[2] == object_id else "incoming",
        }
        for row in rows
    ]


def search_property_index(
    database_path: str | Path,
    property_name: str,
    *,
    property_value: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Return property index entries and their bounded reference chunks."""

    connection = sqlite3.connect(Path(database_path).expanduser().resolve())
    parameters: list[Any] = [property_name]
    value_clause = ""
    if property_value is not None:
        value_clause = " AND property_index.property_value = ?"
        parameters.append(str(property_value))
    parameters.append(max(1, int(limit)))
    rows = connection.execute(
        f"""
        SELECT property_index.property_index_id, property_name_term.value,
               property_index.property_value, property_index.object_count
        FROM property_index
        JOIN terms AS property_name_term
          ON property_name_term.term_id = property_index.property_name_term_id
        WHERE property_name_term.value = ?{value_clause}
        ORDER BY property_index.property_value, property_index.property_index_id
        LIMIT ?
        """,
        parameters,
    ).fetchall()
    results: list[dict[str, Any]] = []
    for row in rows:
        chunk_rows = connection.execute(
            """
            SELECT chunk_key.object_id
            FROM property_index_chunks
            JOIN object_keys AS chunk_key
              ON chunk_key.object_nid = property_index_chunks.chunk_nid
            WHERE property_index_chunks.property_index_id = ?
            ORDER BY property_index_chunks.ordinal
            """,
            (row[0],),
        ).fetchall()
        results.append(
            {
                "property_index_id": row[0],
                "property_name": row[1],
                "property_value": row[2],
                "object_count": row[3],
                "object_ref_chunk_refs": [item[0] for item in chunk_rows],
            }
        )
    connection.close()
    return results


def find_objects_in_bbox(
    database_path: str | Path,
    bbox: Sequence[float],
    *,
    coordinate_frame_ref: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Find indexed objects whose bounds intersect a 2D or 3D query box."""

    if len(bbox) not in (4, 6):
        raise ValueError("bbox must contain 4 or 6 numbers")
    numbers = [float(value) for value in bbox]
    if len(numbers) == 4:
        min_x, min_y, max_x, max_y = numbers
        min_z = max_z = 0.0
    else:
        min_x, min_y, min_z, max_x, max_y, max_z = numbers
    connection = sqlite3.connect(Path(database_path).expanduser().resolve())
    parameters: list[Any] = [min_x, max_x, min_y, max_y, min_z, max_z]
    frame_clause = ""
    if coordinate_frame_ref:
        frame_clause = " AND frame_key.object_id = ?"
        parameters.append(coordinate_frame_ref)
    parameters.append(max(1, int(limit)))
    rows = connection.execute(
        f"""
        SELECT spatial_key.object_id, object_key.object_id, frame_key.object_id,
               geometry_kind_term.value, spatial_entries.point_json,
               source_layer_term.value
        FROM spatial_rtree
        JOIN spatial_entries USING(spatial_rowid)
        JOIN object_keys AS spatial_key
          ON spatial_key.object_nid = spatial_entries.spatial_index_nid
        JOIN object_keys AS object_key
          ON object_key.object_nid = spatial_entries.object_nid
        LEFT JOIN object_keys AS frame_key
          ON frame_key.object_nid = spatial_entries.coordinate_frame_nid
        LEFT JOIN terms AS geometry_kind_term
          ON geometry_kind_term.term_id = spatial_entries.geometry_kind_term_id
        LEFT JOIN terms AS source_layer_term
          ON source_layer_term.term_id = spatial_entries.source_layer_term_id
        WHERE spatial_rtree.max_x >= ? AND spatial_rtree.min_x <= ?
          AND spatial_rtree.max_y >= ? AND spatial_rtree.min_y <= ?
          AND spatial_rtree.max_z >= ? AND spatial_rtree.min_z <= ?
          {frame_clause}
        ORDER BY source_layer_term.value, object_key.object_id
        LIMIT ?
        """,
        parameters,
    ).fetchall()
    connection.close()
    return [
        {
            "spatial_index_id": row[0],
            "object_ref": row[1],
            "coordinate_frame_ref": row[2],
            "geometry_kind": row[3],
            "point": json.loads(row[4]) if row[4] else None,
            "source_layer": row[5],
        }
        for row in rows
    ]


def read_reference_chunk(
    database_path: str | Path,
    reference_chunk_id: str,
) -> dict[str, Any] | None:
    """Read one bounded reference list from its canonical JSONL line."""

    database = Path(database_path).expanduser().resolve()
    connection = sqlite3.connect(database)
    row = connection.execute(
        """
        SELECT resources.relative_path, reference_chunks.byte_offset,
               reference_chunks.byte_length
        FROM object_keys AS chunk_key
        JOIN reference_chunks
          ON reference_chunks.chunk_nid = chunk_key.object_nid
        JOIN resources USING(resource_id)
        WHERE chunk_key.object_id = ?
        """,
        (reference_chunk_id,),
    ).fetchone()
    project_root_row = connection.execute(
        "SELECT value FROM metadata WHERE key = 'project_root'"
    ).fetchone()
    connection.close()
    if row is None or project_root_row is None:
        return None
    path = Path(project_root_row[0]) / str(row[0])
    with path.open("rb") as stream:
        stream.seek(int(row[1]))
        payload = stream.read(int(row[2]))
    return json.loads(payload)


def _create_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE metadata(
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        ) WITHOUT ROWID;
        CREATE TABLE resources(
            resource_id INTEGER PRIMARY KEY,
            relative_path TEXT NOT NULL UNIQUE
        );
        CREATE TABLE terms(
            term_id INTEGER PRIMARY KEY,
            namespace TEXT NOT NULL,
            value TEXT NOT NULL,
            UNIQUE(namespace, value)
        );
        CREATE TABLE object_keys(
            object_nid INTEGER PRIMARY KEY,
            object_id TEXT NOT NULL UNIQUE
        );
        CREATE TABLE objects(
            object_nid INTEGER PRIMARY KEY REFERENCES object_keys(object_nid),
            object_type_term_id INTEGER NOT NULL REFERENCES terms(term_id),
            layer_term_id INTEGER NOT NULL REFERENCES terms(term_id),
            resource_id INTEGER NOT NULL REFERENCES resources(resource_id),
            byte_offset INTEGER NOT NULL,
            byte_length INTEGER NOT NULL,
            content_hash TEXT,
            status_term_id INTEGER REFERENCES terms(term_id),
            title TEXT
        );
        CREATE INDEX objects_by_type ON objects(object_type_term_id);
        CREATE INDEX objects_by_layer ON objects(layer_term_id);
        CREATE INDEX objects_by_status ON objects(status_term_id);
        CREATE INDEX objects_by_resource ON objects(resource_id, byte_offset);
        CREATE TABLE object_alternate_locators(
            object_nid INTEGER NOT NULL REFERENCES object_keys(object_nid),
            resource_id INTEGER NOT NULL REFERENCES resources(resource_id),
            byte_offset INTEGER NOT NULL,
            byte_length INTEGER NOT NULL,
            PRIMARY KEY(object_nid, resource_id, byte_offset)
        ) WITHOUT ROWID;
        CREATE TABLE source_memberships(
            membership_nid INTEGER PRIMARY KEY REFERENCES object_keys(object_nid),
            schema_term_id INTEGER NOT NULL REFERENCES terms(term_id),
            registry_nid INTEGER NOT NULL REFERENCES object_keys(object_nid),
            engine_term_id INTEGER NOT NULL REFERENCES terms(term_id),
            source_record_nid INTEGER NOT NULL REFERENCES object_keys(object_nid),
            handle TEXT,
            reference_kind_term_id INTEGER REFERENCES terms(term_id)
        );
        CREATE INDEX memberships_by_registry
            ON source_memberships(registry_nid, engine_term_id);
        CREATE INDEX memberships_by_source
            ON source_memberships(source_record_nid);
        CREATE TABLE object_search(
            object_nid INTEGER PRIMARY KEY REFERENCES objects(object_nid),
            search_text TEXT NOT NULL
        );
        CREATE TABLE relations(
            relation_id TEXT PRIMARY KEY,
            relation_type_term_id INTEGER REFERENCES terms(term_id),
            source_nid INTEGER REFERENCES object_keys(object_nid),
            target_nid INTEGER REFERENCES object_keys(object_nid),
            graph_layer_term_id INTEGER REFERENCES terms(term_id)
        ) WITHOUT ROWID;
        CREATE INDEX relations_by_source
            ON relations(source_nid, relation_type_term_id);
        CREATE INDEX relations_by_target
            ON relations(target_nid, relation_type_term_id);
        CREATE INDEX relations_by_type ON relations(relation_type_term_id);
        CREATE TABLE property_index(
            property_index_id TEXT PRIMARY KEY,
            property_name_term_id INTEGER NOT NULL REFERENCES terms(term_id),
            property_value TEXT,
            object_count INTEGER NOT NULL
        ) WITHOUT ROWID;
        CREATE INDEX property_index_lookup
            ON property_index(property_name_term_id, property_value);
        CREATE TABLE property_index_chunks(
            property_index_id TEXT NOT NULL REFERENCES property_index(property_index_id),
            ordinal INTEGER NOT NULL,
            chunk_nid INTEGER NOT NULL REFERENCES object_keys(object_nid),
            PRIMARY KEY(property_index_id, ordinal)
        ) WITHOUT ROWID;
        CREATE TABLE spatial_entries(
            spatial_rowid INTEGER PRIMARY KEY,
            spatial_index_nid INTEGER UNIQUE NOT NULL REFERENCES object_keys(object_nid),
            object_nid INTEGER NOT NULL REFERENCES object_keys(object_nid),
            coordinate_frame_nid INTEGER REFERENCES object_keys(object_nid),
            geometry_kind_term_id INTEGER REFERENCES terms(term_id),
            point_json TEXT,
            source_layer_term_id INTEGER REFERENCES terms(term_id)
        );
        CREATE VIRTUAL TABLE spatial_rtree USING rtree(
            spatial_rowid,
            min_x, max_x,
            min_y, max_y,
            min_z, max_z
        );
        CREATE INDEX spatial_by_object ON spatial_entries(object_nid);
        CREATE TABLE reference_chunks(
            chunk_nid INTEGER PRIMARY KEY REFERENCES object_keys(object_nid),
            owner_nid INTEGER NOT NULL REFERENCES object_keys(object_nid),
            role_term_id INTEGER REFERENCES terms(term_id),
            chunk_index INTEGER,
            reference_count INTEGER NOT NULL,
            resource_id INTEGER NOT NULL REFERENCES resources(resource_id),
            byte_offset INTEGER NOT NULL,
            byte_length INTEGER NOT NULL
        );
        CREATE INDEX chunks_by_owner
            ON reference_chunks(owner_nid, role_term_id, chunk_index);
        """
    )


def _index_source_memberships(
    connection: sqlite3.Connection,
    path: Path,
    root: Path,
    term_cache: dict[tuple[str, str], int],
    object_key_cache: dict[str, int],
) -> int:
    count = 0
    for locator, record in _located_jsonl(path, root):
        membership_id = _object_id(
            record,
            locator,
            object_type="SourceRegistryMembership",
            output_name="source_memberships",
        )
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO source_memberships(
                membership_nid, schema_term_id, registry_nid, engine_term_id,
                source_record_nid, handle, reference_kind_term_id
            ) VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _object_nid(connection, object_key_cache, membership_id),
                _term_id(
                    connection,
                    term_cache,
                    "record_schema_version",
                    record.get("schema_version") or "unknown",
                ),
                _object_nid(
                    connection,
                    object_key_cache,
                    record.get("source_registry_object_id"),
                ),
                _term_id(
                    connection,
                    term_cache,
                    "source_engine",
                    record.get("engine") or "unknown",
                ),
                _object_nid(
                    connection,
                    object_key_cache,
                    record.get("source_record_id"),
                ),
                record.get("handle"),
                _term_id(
                    connection,
                    term_cache,
                    "reference_kind",
                    record.get("reference_kind"),
                ),
            ),
        )
        if cursor.rowcount:
            count += 1
    return count


def _iter_relation_graph_records(root: Path) -> Iterable[tuple[int, dict[str, Any]]]:
    """Stream relation graph records: legacy file when present, else derived.

    The unified relation graph is no longer materialized; it is streamed
    from the per-layer relation files (single canonical storage) through
    ``cdm_ir.indexes.iter_relation_graph``.
    """

    path = root / "indexes" / "relation_graph.jsonl"
    if path.is_file():
        for locator, record in _located_jsonl(path, root):
            yield int(locator["line_number"]), record
        return
    from cdm_ir.indexes import iter_relation_graph, relation_graph_roots

    for line_number, record in enumerate(
        iter_relation_graph(relation_graph_roots(root)), start=1
    ):
        yield line_number, record


def _index_relations(
    connection: sqlite3.Connection,
    root: Path,
    term_cache: dict[tuple[str, str], int],
    object_key_cache: dict[str, int],
) -> int:
    count = 0
    for line_number, record in _iter_relation_graph_records(root):
        source_ref, target_ref = _relation_endpoints(record)
        relation_id = str(
            record.get("relation_id")
            or record.get("graph_edge_id")
            or "relation:"
            + _digest(
                "|".join(
                    (
                        str(record.get("relation_type") or ""),
                        str(source_ref or ""),
                        str(target_ref or ""),
                        str(line_number),
                    )
                )
            )
        )
        source_nid = _existing_object_nid(connection, object_key_cache, source_ref)
        target_nid = _existing_object_nid(connection, object_key_cache, target_ref)
        if source_nid is None or target_nid is None:
            continue
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO relations(
                relation_id, relation_type_term_id, source_nid,
                target_nid, graph_layer_term_id
            ) VALUES(?, ?, ?, ?, ?)
            """,
            (
                relation_id,
                _term_id(
                    connection,
                    term_cache,
                    "relation_type",
                    record.get("relation_type") or record.get("edge_type"),
                ),
                source_nid,
                target_nid,
                _term_id(
                    connection,
                    term_cache,
                    "graph_layer",
                    record.get("graph_layer"),
                ),
            ),
        )
        if cursor.rowcount:
            count += 1
    return count


def _index_reference_chunks(
    connection: sqlite3.Connection,
    root: Path,
    term_cache: dict[tuple[str, str], int],
    resource_cache: dict[str, int],
    object_key_cache: dict[str, int],
) -> int:
    path = root / "indexes" / "reference_chunks.jsonl"
    if not path.is_file():
        return 0
    resource_id = _resource_id(
        connection,
        resource_cache,
        str(path.relative_to(root)),
    )
    count = 0
    for locator, record in _located_jsonl(path, root):
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO reference_chunks(
                chunk_nid, owner_nid, role_term_id, chunk_index,
                reference_count, resource_id, byte_offset, byte_length
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _object_nid(
                    connection,
                    object_key_cache,
                    record.get("reference_chunk_id"),
                ),
                _object_nid(connection, object_key_cache, record.get("owner_ref")),
                _term_id(connection, term_cache, "reference_role", record.get("role")),
                record.get("chunk_index"),
                int(record.get("reference_count") or len(record.get("references") or [])),
                resource_id,
                locator["byte_offset"],
                locator["byte_length"],
            ),
        )
        if cursor.rowcount:
            count += 1
    return count


def _index_properties(
    connection: sqlite3.Connection,
    root: Path,
    term_cache: dict[tuple[str, str], int],
    object_key_cache: dict[str, int],
) -> int:
    path = root / "indexes" / "property_index.jsonl"
    count = 0
    for _, record in _located_jsonl(path, root):
        property_index_id = str(record.get("property_index_id"))
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO property_index(
                property_index_id, property_name_term_id,
                property_value, object_count
            ) VALUES(?, ?, ?, ?)
            """,
            (
                property_index_id,
                _term_id(
                    connection,
                    term_cache,
                    "property_name",
                    record.get("property_name"),
                ),
                str(record.get("property_value"))
                if record.get("property_value") is not None
                else None,
                int(record.get("object_count") or 0),
            ),
        )
        for ordinal, chunk_ref in enumerate(record.get("object_ref_chunk_refs") or []):
            connection.execute(
                """
                INSERT OR IGNORE INTO property_index_chunks(
                    property_index_id, ordinal, chunk_nid
                ) VALUES(?, ?, ?)
                """,
                (
                    property_index_id,
                    ordinal,
                    _object_nid(connection, object_key_cache, chunk_ref),
                ),
            )
        if cursor.rowcount:
            count += 1
    return count


def _index_spatial(
    connection: sqlite3.Connection,
    root: Path,
    term_cache: dict[tuple[str, str], int],
    object_key_cache: dict[str, int],
) -> int:
    path = root / "indexes" / "spatial_index.jsonl"
    count = 0
    for _, record in _located_jsonl(path, root):
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO spatial_entries(
                spatial_index_nid, object_nid, coordinate_frame_nid,
                geometry_kind_term_id, point_json, source_layer_term_id
            ) VALUES(?, ?, ?, ?, ?, ?)
            """,
            (
                _object_nid(
                    connection,
                    object_key_cache,
                    record.get("spatial_index_id"),
                ),
                _object_nid(connection, object_key_cache, record.get("object_ref")),
                _object_nid(
                    connection,
                    object_key_cache,
                    record.get("coordinate_frame_ref"),
                ),
                _term_id(
                    connection,
                    term_cache,
                    "geometry_kind",
                    record.get("geometry_kind"),
                ),
                json.dumps(record.get("point"), ensure_ascii=False)
                if record.get("point") is not None
                else None,
                _term_id(
                    connection,
                    term_cache,
                    "source_layer",
                    record.get("source_layer"),
                ),
            ),
        )
        if not cursor.rowcount:
            continue
        bounds = _spatial_bounds(record)
        connection.execute(
            "INSERT INTO spatial_rtree VALUES(?, ?, ?, ?, ?, ?, ?)",
            (cursor.lastrowid, *bounds),
        )
        count += 1
    return count


def _jsonl_outputs(manifest: Mapping[str, Any]) -> Iterable[tuple[str, str]]:
    containers = (manifest.get("outputs"), manifest.get("artifacts"))
    seen: set[str] = set()
    for container in containers:
        if not isinstance(container, Mapping):
            continue
        for key, value in container.items():
            if isinstance(value, str) and value.endswith(".jsonl") and value not in seen:
                seen.add(value)
                yield str(key), value


def _located_jsonl(path: Path, root: Path) -> Iterable[tuple[dict[str, Any], dict[str, Any]]]:
    if not path.is_file():
        return
    relative_path = str(path.relative_to(root))
    offset = 0
    with path.open("rb") as stream:
        for line_number, line in enumerate(stream, start=1):
            length = len(line)
            if line.strip():
                yield (
                    {
                        "file_path": relative_path,
                        "line_number": line_number,
                        "byte_offset": offset,
                        "byte_length": length,
                    },
                    json.loads(line),
                )
            offset += length


def _object_type(record: Mapping[str, Any], output_name: str) -> str:
    return str(
        record.get("object_type")
        or OUTPUT_OBJECT_TYPES.get(output_name)
        or output_name
    )


def _object_id(
    record: Mapping[str, Any],
    locator: Mapping[str, Any],
    *,
    object_type: str,
    output_name: str,
) -> str:
    preferred_key = OUTPUT_ID_KEYS.get(output_name)
    if preferred_key and record.get(preferred_key) not in (None, ""):
        return str(record[preferred_key])
    for key in ID_KEYS:
        value = record.get(key)
        if value not in (None, ""):
            candidate = str(value)
            if object_type == "EvidenceCard" and key == "evidence_id":
                return "evidence-card:" + candidate
            return candidate
    if object_type == "SourceObjectSummary" and record.get("source_record_ref"):
        return "source-object-summary:" + _digest(str(record["source_record_ref"]))
    if output_name == "card_terms" and record.get("card_ref"):
        return "card-terms:" + _digest(str(record["card_ref"]))
    return "indexed-record:" + _digest(
        f"{locator['file_path']}|{locator['line_number']}|{object_type}"
    )


def _object_nid(
    connection: sqlite3.Connection,
    cache: dict[str, int],
    object_id: Any,
) -> int | None:
    if object_id in (None, ""):
        return None
    value = str(object_id)
    cached = cache.get(value)
    if cached is not None:
        return cached
    cursor = connection.execute(
        "INSERT OR IGNORE INTO object_keys(object_id) VALUES(?)",
        (value,),
    )
    if cursor.rowcount:
        result = int(cursor.lastrowid)
    else:
        row = connection.execute(
            "SELECT object_nid FROM object_keys WHERE object_id = ?",
            (value,),
        ).fetchone()
        result = int(row[0])
    cache[value] = result
    return result


def _existing_object_nid(
    connection: sqlite3.Connection,
    cache: dict[str, int],
    object_id: Any,
) -> int | None:
    if object_id in (None, ""):
        return None
    value = str(object_id)
    cached = cache.get(value)
    if cached is not None:
        return cached
    row = connection.execute(
        "SELECT object_nid FROM object_keys WHERE object_id = ?",
        (value,),
    ).fetchone()
    if row is None:
        return None
    result = int(row[0])
    cache[value] = result
    return result


def _resource_id(
    connection: sqlite3.Connection,
    cache: dict[str, int],
    relative_path: str,
) -> int:
    cached = cache.get(relative_path)
    if cached is not None:
        return cached
    cursor = connection.execute(
        "INSERT OR IGNORE INTO resources(relative_path) VALUES(?)",
        (relative_path,),
    )
    if cursor.rowcount:
        result = int(cursor.lastrowid)
    else:
        row = connection.execute(
            "SELECT resource_id FROM resources WHERE relative_path = ?",
            (relative_path,),
        ).fetchone()
        result = int(row[0])
    cache[relative_path] = result
    return result


def _term_id(
    connection: sqlite3.Connection,
    cache: dict[tuple[str, str], int],
    namespace: str,
    value: Any,
) -> int | None:
    if value in (None, ""):
        return None
    key = (namespace, str(value))
    cached = cache.get(key)
    if cached is not None:
        return cached
    cursor = connection.execute(
        "INSERT OR IGNORE INTO terms(namespace, value) VALUES(?, ?)",
        key,
    )
    if cursor.rowcount:
        result = int(cursor.lastrowid)
    else:
        row = connection.execute(
            "SELECT term_id FROM terms WHERE namespace = ? AND value = ?",
            key,
        ).fetchone()
        result = int(row[0])
    cache[key] = result
    return result


def _relation_endpoints(record: Mapping[str, Any]) -> tuple[str | None, str | None]:
    return (
        _first_string(record, ("source_ref", "subject_ref", "from_ref", "source")),
        _first_string(record, ("target_ref", "object_ref", "to_ref", "target")),
    )


def _first_string(record: Mapping[str, Any], keys: Sequence[str]) -> str | None:
    for key in keys:
        value = record.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _status(record: Mapping[str, Any]) -> str | None:
    for key in ("information_status", "completeness_status", "semantic_status", "status"):
        value = record.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _title(record: Mapping[str, Any]) -> str | None:
    for key in ("title", "name", "drawing_number", "member_mark", "handle"):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _search_text(record: Mapping[str, Any]) -> str:
    values: list[str] = []
    for key in ("title", "name", "summary", "drawing_number", "member_mark", "scope_raw"):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    for sequence_key in ("member_marks", "aliases"):
        values.extend(
            str(value)
            for value in record.get(sequence_key) or []
            if value not in (None, "")
        )
    payload = record.get("payload")
    if isinstance(payload, Mapping):
        for key in ("value", "plain_text", "contents", "dimension_text"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                values.append(value.strip())
    return " ".join(dict.fromkeys(values))


def _spatial_bounds(record: Mapping[str, Any]) -> tuple[float, float, float, float, float, float]:
    bbox = record.get("bbox")
    if isinstance(bbox, Sequence) and not isinstance(bbox, (str, bytes)) and len(bbox) >= 4:
        numbers = [float(value) for value in bbox]
        if len(numbers) >= 6:
            return numbers[0], numbers[3], numbers[1], numbers[4], numbers[2], numbers[5]
        return numbers[0], numbers[2], numbers[1], numbers[3], 0.0, 0.0
    point = record.get("point")
    if isinstance(point, Sequence) and not isinstance(point, (str, bytes)) and len(point) >= 2:
        numbers = [float(value) for value in point]
        z = numbers[2] if len(numbers) >= 3 else 0.0
        return numbers[0], numbers[0], numbers[1], numbers[1], z, z
    return 0.0, 0.0, 0.0, 0.0, 0.0, 0.0


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


from cdm_ir.core.io import write_json as _write_json  # noqa: E402（IO 收敛到 core）
