"""Family routing: DeepSeek → chat/completions, OpenAI/terra → /v1/responses.

Lab-proven split. Custom chat/completions endpoints stay on chat unless they
look like terra / official OpenAI. This module does not default lab EDGEFN URLs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse


TRANSPORT_RESPONSES = "responses"
TRANSPORT_CHAT = "chat_completions"
FAMILY_OPENAI = "openai"
FAMILY_DEEPSEEK = "deepseek"
DEEPSEEK_HOSTS = frozenset({"api.deepseek.com", "api.edgefn.net"})
PROVIDER_ALIASES = {"deepseek": "deepseek-chat"}


def fold_provider_name(name: str) -> str:
    return str(name or "").strip().casefold().replace("_", "-")


def canonical_provider_id(name: str) -> str:
    folded = fold_provider_name(name)
    return PROVIDER_ALIASES.get(folded, folded)


def is_deepseek_model_name(model: str) -> bool:
    """Family key: model id prefix `deepseek*`, not provider id or host."""

    return fold_provider_name(model).startswith("deepseek")


def _host(base_url: str) -> str:
    return (urlparse(str(base_url or "")).hostname or "").strip().casefold()


def resolve_family(
    *,
    provider_id: str = "",
    model: str = "",
    base_url: str = "",
) -> str:
    folded_id = canonical_provider_id(provider_id)
    if is_deepseek_model_name(model):
        return FAMILY_DEEPSEEK
    if fold_provider_name(folded_id).startswith("deepseek"):
        return FAMILY_DEEPSEEK
    if _host(base_url) in DEEPSEEK_HOSTS:
        return FAMILY_DEEPSEEK
    return FAMILY_OPENAI


def _looks_responses(provider_id: str, model: str, base_url: str) -> bool:
    blob = f"{provider_id} {model}".casefold()
    if "terra" in blob:
        return True
    host = _host(base_url)
    if host == "api.openai.com":
        return True
    port = urlparse(str(base_url or "")).port
    if host in {"127.0.0.1", "localhost"} and port == 8317:
        return True
    return False


def resolve_transport(
    *,
    provider_id: str = "",
    model: str = "",
    base_url: str = "",
    explicit: str | None = None,
) -> str:
    chosen = str(explicit or "").strip().casefold().replace("-", "_")
    if chosen in {TRANSPORT_RESPONSES, "response"}:
        return TRANSPORT_RESPONSES
    if chosen in {TRANSPORT_CHAT, "chat", "deepseek"}:
        return TRANSPORT_CHAT
    if resolve_family(provider_id=provider_id, model=model, base_url=base_url) == FAMILY_DEEPSEEK:
        return TRANSPORT_CHAT
    if _looks_responses(provider_id, model, base_url):
        return TRANSPORT_RESPONSES
    return TRANSPORT_CHAT


@dataclass(frozen=True, slots=True)
class Route:
    transport: str
    family: str
    provider_id: str
    model: str
    base_url: str

    def to_dict(self) -> dict[str, str]:
        return {
            "transport": self.transport,
            "family": self.family,
            "provider_id": self.provider_id,
            "model": self.model,
            "base_url": self.base_url,
        }


def resolve_route(
    provider_id: str = "",
    *,
    model: str | None = None,
    base_url: str | None = None,
    transport: str | None = None,
) -> Route:
    from cdm_ir.vnext.http_provider import (
        BUILTIN_DEEPSEEK_IDS,
        BUILTIN_QWEN_IDS,
        DASHSCOPE_BASE_URL,
        DEEPSEEK_BASE_URL,
        QWEN_WIRE_MODELS,
    )
    from cdm_ir.vnext.provider_registry import load_provider_records

    folded = canonical_provider_id(provider_id)
    record = load_provider_records().get(folded) if folded else None
    chosen_model = str(model or (record or {}).get("model") or "").strip()
    chosen_url = str(base_url or (record or {}).get("base_url") or "").strip()
    if not chosen_model and folded in BUILTIN_DEEPSEEK_IDS:
        chosen_model = folded
    if not chosen_url and folded in BUILTIN_DEEPSEEK_IDS:
        chosen_url = DEEPSEEK_BASE_URL
    if not chosen_model and folded in BUILTIN_QWEN_IDS:
        chosen_model = QWEN_WIRE_MODELS[folded]
    if not chosen_url and folded in BUILTIN_QWEN_IDS:
        chosen_url = DASHSCOPE_BASE_URL
    family = resolve_family(provider_id=folded, model=chosen_model, base_url=chosen_url)
    line = resolve_transport(
        provider_id=folded,
        model=chosen_model,
        base_url=chosen_url,
        explicit=transport,
    )
    return Route(
        transport=line,
        family=family,
        provider_id=folded,
        model=chosen_model,
        base_url=chosen_url,
    )


def annotate_catalog(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    annotated: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        kind = str(item.get("kind") or "")
        if kind in {"deepseek", "openai_compat"}:
            route = resolve_route(str(item.get("id") or ""), model=str(item.get("model") or ""))
            item["transport"] = route.transport
            item["family"] = route.family
        annotated.append(item)
    return annotated


__all__ = [
    "DEEPSEEK_HOSTS",
    "FAMILY_DEEPSEEK",
    "FAMILY_OPENAI",
    "PROVIDER_ALIASES",
    "TRANSPORT_CHAT",
    "TRANSPORT_RESPONSES",
    "Route",
    "annotate_catalog",
    "canonical_provider_id",
    "fold_provider_name",
    "is_deepseek_model_name",
    "resolve_family",
    "resolve_route",
    "resolve_transport",
]
