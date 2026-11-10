"""L2 document-channel operations this package owns."""

from .builder import build_document_graph
from .partition import partition_sheet_contents
from .title_block_ladder import apply_ladder_to_documents

OPERATIONS = {
    "L2_document_graph": build_document_graph,
    "L2_sheet_packages": partition_sheet_contents,
    "title_block_ladder": apply_ladder_to_documents,
}

__all__ = ["OPERATIONS", *OPERATIONS]
