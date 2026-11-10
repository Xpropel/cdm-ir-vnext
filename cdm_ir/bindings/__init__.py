"""L4.5 evidence-to-slot binding kernel.

This package is the only place that decides which evidence belongs to which
object slot. Observation, assertion, model, and geometry layers must not
re-implement that decision.
"""

from __future__ import annotations

from cdm_ir.bindings.anchors import (
    ANCHOR_KINDS,
    AnchorHit,
    DetailRegion,
    classify_anchor,
    cluster_detail_region,
)
from cdm_ir.bindings.canonicalization import (
    merge_column_variants,
    normalize_member_mark,
)
from cdm_ir.bindings.diagnostics import readiness_report, root_cause
from cdm_ir.bindings.models import (
    ELEMENT_CLASSES,
    LIFECYCLE_STATES,
    REASON_CODES,
    RESOLVED_STATUSES,
    SLOT_STATUSES,
    BindingEdge,
    ObjectBindingState,
    SlotResolution,
    SlotValue,
    is_resolved_status,
)
from cdm_ir.bindings.candidate_edges import build_beam_edges
from cdm_ir.bindings.pile_cap_regions import harvest_detail_cap_verticals
from cdm_ir.bindings.constraints import hard_constraints_ok, is_group_annotation
from cdm_ir.bindings.propagation import derive_toe, propagate_type_invariants
from cdm_ir.bindings.solver import closed_set_question, match_min_cost
from cdm_ir.bindings.readiness import (
    TASK_REQUIRED_SLOTS,
    TASKS,
    evaluate_readiness,
    task_slots,
)
from cdm_ir.bindings.slot_contracts import (
    SLOT_CONTRACTS,
    empty_slots,
    required_slots,
)

__all__ = [
    "ANCHOR_KINDS",
    "AnchorHit",
    "BindingEdge",
    "DetailRegion",
    "ELEMENT_CLASSES",
    "LIFECYCLE_STATES",
    "ObjectBindingState",
    "REASON_CODES",
    "RESOLVED_STATUSES",
    "SLOT_CONTRACTS",
    "SLOT_STATUSES",
    "SlotResolution",
    "SlotValue",
    "TASKS",
    "TASK_REQUIRED_SLOTS",
    "build_beam_edges",
    "classify_anchor",
    "closed_set_question",
    "cluster_detail_region",
    "derive_toe",
    "hard_constraints_ok",
    "harvest_detail_cap_verticals",
    "is_group_annotation",
    "match_min_cost",
    "empty_slots",
    "evaluate_readiness",
    "is_resolved_status",
    "merge_column_variants",
    "normalize_member_mark",
    "propagate_type_invariants",
    "readiness_report",
    "required_slots",
    "root_cause",
    "task_slots",
]
