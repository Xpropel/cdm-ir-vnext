"""Plan-document intake: parse inbox references into Ground plan facts."""

from __future__ import annotations

from ..playbook import Playbook, PlaybookStep


PLAN_INTAKE = Playbook(
    playbook_id="plan_intake",
    version="1.0.0",
    title="Construction plan intake",
    default_skill_ids=(
        "constitution.grounded",
        "task.deterministic_plan_intake",
    ),
    allowed_object_types=(),
    steps=(
        PlaybookStep(
            step_id="intake",
            kind="capability",
            capability_id="plan.intake",
            arguments={"inbox_entry_id": "$playbook.search_text"},
            on_error="stop",
            admit_emitted=True,
        ),
    ),
    commit_after="",
    assemble=None,
    default_search_text="",
    on_empty_extract="continue",
)
