from cdm_ir.kernel.store import AppendOnlyJsonlStore

from .models import Claim, ObjectDraft, PropertyHypothesis, RelationDraft, UnresolvedSlot


class WorkspaceStore(AppendOnlyJsonlStore):
    allowed_origins = frozenset(("code", "llm", "human"))
    allowed_model_types = (
        Claim,
        ObjectDraft,
        RelationDraft,
        PropertyHypothesis,
        UnresolvedSlot,
    )
