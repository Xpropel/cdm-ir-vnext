"""Reference-oriented project storage."""

from .envelope import (
    Derivation,
    RecordEnvelope,
    RecordWriter,
    iter_dataset,
    verify_dataset,
)
from .reference_db import (
    build_reference_database,
    find_objects_in_bbox,
    object_neighbors,
    read_indexed_object,
    read_indexed_relation,
    read_reference_chunk,
    search_indexed_objects,
    search_property_index,
)

__all__ = [
    "Derivation",
    "RecordEnvelope",
    "RecordWriter",
    "build_reference_database",
    "iter_dataset",
    "verify_dataset",
    "find_objects_in_bbox",
    "object_neighbors",
    "read_indexed_object",
    "read_indexed_relation",
    "read_reference_chunk",
    "search_indexed_objects",
    "search_property_index",
]
