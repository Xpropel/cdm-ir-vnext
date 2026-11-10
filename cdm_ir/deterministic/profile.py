"""Identity stamp for deterministic sessions. Not an authorization source."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DeterministicProfile:
    actor: str = "deterministic_runner"
    session_kind: str = "deterministic"
    default_skill_ids: tuple[str, ...] = (
        "constitution.grounded",
        "task.deterministic_axis_grid",
    )

    def __post_init__(self) -> None:
        if self.actor != "deterministic_runner":
            raise ValueError("DeterministicProfile.actor is a stamp, not a grant source")
        if self.session_kind != "deterministic":
            raise ValueError("DeterministicProfile.session_kind is fixed for this wave")
        object.__setattr__(self, "default_skill_ids", tuple(self.default_skill_ids))


__all__ = ["DeterministicProfile"]
