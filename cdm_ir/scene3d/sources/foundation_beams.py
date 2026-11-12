"""Foundation beam cards (``family = "foundation_beam"``, one per span); see ``foundations`` for the
reading and the ctx. A span is ``hosted_by`` the raft it lies in (mapped to the raft card in the
assembly, ``foundations.family_cards``)."""

from __future__ import annotations

from typing import Any

from cdm_ir.scene3d.sources.foundations import family_cards, read

FAMILY = "foundation_beam"


def cards(ctx: Any) -> list[dict[str, Any]]:
    return family_cards(ctx, FAMILY)


def type_cards(ctx: Any) -> list[dict[str, Any]]:
    return [card for card in read(ctx).types if card["family"] == FAMILY]


__all__ = ["FAMILY", "cards", "type_cards"]
