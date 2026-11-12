"""Foundation beam cards (``family = "foundation_beam"``, one per span); see ``foundations`` for the
reading and the ctx."""

from __future__ import annotations

from typing import Any

from cdm_ir.scene3d.sources.foundations import read

FAMILY = "foundation_beam"


def cards(ctx: Any) -> list[dict[str, Any]]:
    return [card for card in read(ctx).instances if card["family"] == FAMILY]


def type_cards(ctx: Any) -> list[dict[str, Any]]:
    return [card for card in read(ctx).types if card["family"] == FAMILY]


__all__ = ["FAMILY", "cards", "type_cards"]
