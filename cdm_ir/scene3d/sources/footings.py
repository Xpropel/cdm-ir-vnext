"""Isolated footing cards (``family = "footing"``); see ``foundations`` for the reading and the ctx.
With the ``AssemblyContext`` the registry gets type and instance cards (``foundations.family_cards``)."""

from __future__ import annotations

from typing import Any

from cdm_ir.scene3d.sources.foundations import family_cards, read

FAMILY = "footing"


def cards(ctx: Any) -> list[dict[str, Any]]:
    return family_cards(ctx, FAMILY)


def type_cards(ctx: Any) -> list[dict[str, Any]]:
    return [card for card in read(ctx).types if card["family"] == FAMILY]


__all__ = ["FAMILY", "cards", "type_cards"]
