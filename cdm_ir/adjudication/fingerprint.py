"""案件指纹：与 ``cdm_ir.llm.cache.request_key`` 同一算法家族。"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping


def canonical_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _excerpt_text(value: Any) -> Any:
    if isinstance(value, Mapping) and "text" in value:
        return value.get("text")
    return value


def _fingerprint_material(payload: Mapping[str, Any]) -> dict[str, Any]:
    """摘录 provenance（path）与装配 ``edge_id`` 不进指纹，避免投影回写误伤缓存。"""

    material = {key: value for key, value in payload.items() if key != "case_fingerprint"}
    subject = material.get("subject")
    if isinstance(subject, Mapping) and "edge_id" in subject:
        material = dict(material)
        material["subject"] = {
            key: value for key, value in subject.items() if key != "edge_id"
        }
    card = material.get("knowledge_card")
    if not isinstance(card, Mapping):
        return material
    excerpts = card.get("excerpts")
    if not isinstance(excerpts, Mapping):
        return material
    material = dict(material)
    card = dict(card)
    card["excerpts"] = {
        str(key): _excerpt_text(value) for key, value in excerpts.items()
    }
    material["knowledge_card"] = card
    return material


def case_fingerprint(payload: Mapping[str, Any]) -> str:
    """sha256(规范化 JSON)，不含 ``case_fingerprint`` 自身。"""

    digest = hashlib.sha256(
        canonical_json(_fingerprint_material(payload)).encode("utf-8")
    ).hexdigest()
    return f"sha256:{digest}"


def attach_fingerprint(payload: dict[str, Any]) -> dict[str, Any]:
    payload.pop("case_fingerprint", None)
    payload["case_fingerprint"] = case_fingerprint(payload)
    return payload
