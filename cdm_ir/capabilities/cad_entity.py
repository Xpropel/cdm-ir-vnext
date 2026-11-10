"""cad-entity keys for 600DPI hit-index alignment. No path / png / pixel."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def cad_entity_key(
    drawing_id: str,
    handle: str | None = None,
    *,
    instance_id: str | None = None,
    entity: Mapping[str, Any] | None = None,
) -> str | None:
    """Return ``cad-entity:{drawing}:{handle|instance_id}`` or None."""

    drawing = str(drawing_id or "").strip()
    token = str(instance_id or handle or "").strip()
    if not token and isinstance(entity, Mapping):
        token = str(
            entity.get("instance_id")
            or entity.get("handle")
            or ""
        ).strip()
        if not token:
            token = handle_from_ref(
                entity.get("cad_object_ref") or entity.get("source_record_id")
            ) or ""
    if not drawing or not token:
        return None
    if ":" in token and not token.startswith("cad-entity:"):
        token = token.rsplit(":", 1)[-1]
    if not token:
        return None
    return f"cad-entity:{drawing}:{token}"


def handle_from_ref(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.startswith("cad-entity:"):
        parts = text.split(":")
        return parts[-1] if len(parts) >= 3 else None
    if ":" in text:
        return text.rsplit(":", 1)[-1] or None
    return text


__all__ = ["cad_entity_key", "handle_from_ref"]
