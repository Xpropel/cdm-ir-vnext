"""Sump (集水坑) cards (``family = "sump"``); see ``foundations`` for the reading and the ctx.

A sump is ``part_of`` the raft it lies in, referred to as ``raft:<drawing_id>:<mark>``.
"""

from __future__ import annotations

from typing import Any

from cdm_ir.scene3d.sources.foundations import read

FAMILY = "sump"


def cards(ctx: Any) -> list[dict[str, Any]]:
    return [card for card in read(ctx).instances if card["family"] == FAMILY]


def type_cards(ctx: Any) -> list[dict[str, Any]]:
    return [card for card in read(ctx).types if card["family"] == FAMILY]


__all__ = ["FAMILY", "cards", "type_cards"]
