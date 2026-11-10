"""Read-only adapters that turn legacy packages into immutable Ground facts."""

from .legacy_packages import ImportReport, LegacyGroundImporter
from .parser_pack import ParserPackGroundImporter, ParserPackImportReport

__all__ = [
    "ImportReport", "LegacyGroundImporter", "ParserPackGroundImporter",
    "ParserPackImportReport",
]
