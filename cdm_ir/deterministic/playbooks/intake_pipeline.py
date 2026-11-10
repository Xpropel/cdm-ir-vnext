"""B-route intake: census/regions/title/axis/specialists. No compose or commit."""

from __future__ import annotations

from ..playbook import Playbook, PlaybookStep


INTAKE_PIPELINE = Playbook(
    playbook_id="intake_pipeline",
    version="1.0.0",
    title="Project intake census",
    default_skill_ids=(
        "constitution.grounded",
        "task.deterministic_intake",
    ),
    allowed_object_types=(),
    steps=(
        PlaybookStep(
            step_id="census",
            kind="capability",
            capability_id="extract.sheet_census",
            arguments={},
            on_error="stop",
            admit_emitted=True,
        ),
        PlaybookStep(
            step_id="regions",
            kind="capability",
            capability_id="extract.region_extractor",
            arguments={},
            on_error="continue",
            admit_emitted=True,
            paginate=True,
        ),
        PlaybookStep(
            step_id="title",
            kind="capability",
            capability_id="extract.title_block_extractor",
            arguments={},
            on_error="continue",
            admit_emitted=True,
        ),
        # Without this step nothing writes axis_source/axis_member/axis_grid at
        # import time, so picking an axis line resolves against an empty store.
        PlaybookStep(
            step_id="axis",
            kind="capability",
            capability_id="extract.axis_grid",
            arguments={},
            on_error="continue",
            admit_emitted=True,
        ),
        PlaybookStep(
            step_id="structure_specialists",
            kind="capability",
            capability_id="extract.structure_specialist_ground",
            arguments={},
            on_error="continue",
            admit_emitted=True,
        ),
    ),
    commit_after="",
    assemble=None,
    on_empty_extract="continue",
)
