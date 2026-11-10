"""Text-channel LLM operations this package owns."""

from .datums import extract_project_datums
from .notes import extract_notes_rules
from .orchestrator import run_reading_stages
from .rebar_notation import parse_pingfa_annotations
from .schedules import build_structured_tables
from .scope_binding import bind_scope_to_objects

OPERATIONS = {
    "reading_knowledge": run_reading_stages,
    "reading.datums": extract_project_datums,
    "reading.schedules": build_structured_tables,
    "reading.notes": extract_notes_rules,
    "reading.rebar": parse_pingfa_annotations,
    "reading.scope": bind_scope_to_objects,
}

__all__ = ["OPERATIONS", *OPERATIONS]
