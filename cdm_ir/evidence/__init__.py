"""Sheet and View evidence indexing public API."""

from .builder import build_sheet_evidence
from .models import EvidenceRelation, KeyTextReference, SheetViewEvidence

__all__ = [
    "SCHEMA_ID",
    "SCHEMA_VERSION",
    "EvidenceRelation",
    "KeyTextReference",
    "PresenterView",
    "SheetPresenterView",
    "SheetViewEvidence",
    "build_project_view",
    "build_sheet_evidence",
]


def __getattr__(name: str):
    if name in {
        "SCHEMA_ID",
        "SCHEMA_VERSION",
        "PresenterView",
        "SheetPresenterView",
        "build_project_view",
    }:
        from . import presenter_view

        return getattr(presenter_view, name)
    raise AttributeError(name)
