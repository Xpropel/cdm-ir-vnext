"""In-process playbook registry. Built-ins: axis_grid_pipeline and intake_pipeline."""

from __future__ import annotations

from .playbook import Playbook


_PLAYBOOKS: dict[str, Playbook] = {}


def register(playbook: Playbook) -> Playbook:
    _PLAYBOOKS[playbook.playbook_id] = playbook
    return playbook


def get(playbook_id: str) -> Playbook:
    try:
        return _PLAYBOOKS[playbook_id]
    except KeyError as error:
        raise KeyError(f"unknown playbook: {playbook_id}") from error


def list_playbooks() -> tuple[Playbook, ...]:
    return tuple(_PLAYBOOKS[key] for key in sorted(_PLAYBOOKS))


def register_builtin() -> None:
    from .playbooks.axis_grid_pipeline import AXIS_GRID_PIPELINE
    from .playbooks.intake_pipeline import INTAKE_PIPELINE
    from .playbooks.plan_intake import PLAN_INTAKE

    register(AXIS_GRID_PIPELINE)
    register(INTAKE_PIPELINE)
    register(PLAN_INTAKE)


__all__ = ["get", "list_playbooks", "register", "register_builtin"]
