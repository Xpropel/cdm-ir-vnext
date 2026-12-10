"""Map dsh llm.* / settings.mutate / credentials.set onto desktop provider URLs."""

from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import urlparse

from cdm_ir.vnext.dsh_host import DshHostClient, DshHostError
from cdm_ir.vnext.provider_registry import (
    PROVIDERS_SCHEMA,
    public_record,
)

_SECRET_KEYS = frozenset({"api_key", "secret", "token", "authorization"})


def _kind_for(provider_id: str) -> str:
    folded = str(provider_id or "").strip().casefold()
    if folded == "scripted":
        return "scripted"
    if folded in {"cursor-cli", "codex-cli"}:
        return "cli"
    if folded.startswith("deepseek"):
        return "deepseek"
    return "openai_compat"


def _first_model(groups: Mapping[str, Mapping[str, Any]], provider_id: str) -> str:
    group = groups.get(provider_id) or {}
    models = group.get("models") if isinstance(group.get("models"), list) else []
    if models and isinstance(models[0], Mapping):
        return str(models[0].get("id") or "")
    return ""


def _model_groups(payload: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for item in payload.get("groups") or ():
        if not isinstance(item, Mapping):
            continue
        group_id = str(item.get("id") or "")
        if group_id:
            groups[group_id] = dict(item)
    return groups


def _pi_ai_profiles(described: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    for namespace in described.get("namespaces") or ():
        if not isinstance(namespace, Mapping):
            continue
        if str(namespace.get("ns") or "") != "llm-pi-ai":
            continue
        value = namespace.get("value") if isinstance(namespace.get("value"), Mapping) else {}
        providers = value.get("providers") if isinstance(value.get("providers"), Mapping) else {}
        return {
            str(key): dict(row)
            for key, row in providers.items()
            if isinstance(row, Mapping)
        }
    return {}


_EFFORT_ORDER = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
_CATALOG_PRIORITY = {
    "deepseek-v4-flash": 0,
    "deepseek-v4-pro": 1,
    "bailian-deepseek": 2,
    "bailian-qwen": 3,
}


def _profile_reasoning_info(profile: Mapping[str, Any]) -> tuple[list[str], str | None]:
    models = profile.get("models") if isinstance(profile.get("models"), list) else []
    efforts: list[str] = []
    if models and isinstance(models[0], Mapping):
        raw_efforts = models[0].get("reasoningEfforts")
        if isinstance(raw_efforts, Mapping):
            present = {str(key).strip().lower() for key in raw_efforts.keys()}
            efforts = [lvl for lvl in _EFFORT_ORDER if lvl in present]
    raw_default = profile.get("reasoning")
    default_effort = str(raw_default).strip().lower() if isinstance(raw_default, str) and raw_default.strip() else None
    if default_effort and efforts and default_effort not in efforts:
        default_effort = efforts[-1]
    return efforts, default_effort


def _vendor_group_for(provider_id: str, profile: Mapping[str, Any]) -> str:
    base_url = str(profile.get("baseURL") or profile.get("base_url") or "").strip()
    if base_url:
        host = (urlparse(base_url).hostname or "").strip().lower()
        if host:
            return host
    folded = str(provider_id or "").strip().lower()
    if folded.startswith("bailian-"):
        return "dashscope.aliyuncs.com"
    if folded.startswith("deepseek-"):
        return "api.deepseek.com"
    return folded or "other"


def catalog_from_dsh(client: DshHostClient) -> dict[str, Any]:
    providers = client.llm_providers()
    models = client.llm_models()
    groups = _model_groups(models)
    try:
        profiles = _pi_ai_profiles(client.settings_describe())
    except DshHostError:
        profiles = {}
    rows: list[dict[str, Any]] = []
    for item in providers.get("providers") or ():
        if not isinstance(item, Mapping):
            continue
        provider_id = str(item.get("provider") or "").strip()
        if not provider_id:
            continue
        model = _first_model(groups, provider_id)
        profile = profiles.get(provider_id) or {}
        efforts, default_effort = _profile_reasoning_info(profile)
        row: dict[str, Any] = {
            "id": provider_id,
            "display_name": str(item.get("displayName") or provider_id),
            "kind": _kind_for(provider_id),
            "available": bool(item.get("active")),
            "vendor_group": _vendor_group_for(provider_id, profile),
        }
        if model:
            row["model"] = model
        if efforts:
            row["reasoning_efforts"] = efforts
            if default_effort:
                row["default_reasoning_effort"] = default_effort
        rows.append(row)
    rows.sort(
        key=lambda r: (
            _CATALOG_PRIORITY.get(str(r.get("id") or ""), 50),
            str(r.get("vendor_group") or ""),
            str(r.get("id") or ""),
        )
    )
    return {"providers": rows, "source": "dsh"}


def settings_from_dsh(client: DshHostClient) -> dict[str, Any]:
    providers = client.llm_providers()
    models = client.llm_models()
    groups = _model_groups(models)
    try:
        profiles = _pi_ai_profiles(client.settings_describe())
    except DshHostError:
        profiles = {}
    rows: list[dict[str, Any]] = []
    for item in providers.get("providers") or ():
        if not isinstance(item, Mapping):
            continue
        provider_id = str(item.get("provider") or "").strip()
        ns = str(item.get("settingsNs") or "").strip()
        if not provider_id or not ns:
            continue
        profile = profiles.get(provider_id) or {}
        profile_models = profile.get("models") if isinstance(profile.get("models"), list) else []
        if profile_models and isinstance(profile_models[0], Mapping):
            model = str(profile_models[0].get("id") or "")
        else:
            model = _first_model(groups, provider_id)
        base_url = str(profile.get("baseURL") or profile.get("base_url") or "")
        rows.append({
            "id": provider_id,
            "display_name": str(
                profile.get("displayName") or item.get("displayName") or provider_id
            ),
            "base_url": base_url,
            "model": model or provider_id,
            "timeout_seconds": float(profile.get("timeout_seconds") or 180.0),
            "api_key_ref": _public_key_ref(profile.get("apiKeyEnv"), provider_id),
            "kind": "openai_compat",
        })
    return {"schema_version": PROVIDERS_SCHEMA, "providers": rows, "source": "dsh"}


def _env_ref(provider_id: str) -> str:
    folded = "".join(ch if ch.isalnum() else "_" for ch in provider_id.upper())
    return f"CDM_{folded}_API_KEY"


def _public_key_ref(api_key_env: Any, provider_id: str) -> str:
    raw = str(api_key_env or "").strip() or f"file:{provider_id}"
    if ":" not in raw:
        return f"env:{raw}"
    return raw


def upsert_via_dsh(client: DshHostClient, item: Mapping[str, Any]) -> dict[str, Any]:
    from cdm_ir.vnext.provider_registry import _validated_custom

    cleaned = {
        key: value
        for key, value in item.items()
        if str(key).strip().casefold() not in _SECRET_KEYS
    }
    record = public_record(_validated_custom(cleaned))
    api_key = str(item.get("api_key") or "").strip()
    env_ref = _env_ref(record["id"])
    client.settings_mutate("llm-pi-ai", [{
        "op": "set",
        "path": ["providers", record["id"]],
        "value": {
            "displayName": record["display_name"],
            "api": "openai-completions",
            "baseURL": record["base_url"],
            "models": [{"id": record["model"], "name": record["model"]}],
            "apiKeyEnv": env_ref,
        },
    }])
    if api_key:
        from cdm_ir.vnext.credentials import upsert_credential_slot

        client.credentials_set(env_ref, api_key)
        upsert_credential_slot(record["id"], api_key)
        record = dict(record)
        record["api_key_ref"] = f"env:{env_ref}"
    return record


def delete_via_dsh(client: DshHostClient, provider_id: str) -> dict[str, Any]:
    from cdm_ir.vnext.http_provider import fold_provider_name
    from cdm_ir.vnext.provider_registry import _invalid

    folded = fold_provider_name(provider_id)
    if not folded:
        raise _invalid("provider id is required", provider_code="provider-id")
    client.settings_mutate("llm-pi-ai", [{
        "op": "unset",
        "path": ["providers", folded],
    }])
    return {"id": folded, "deleted": True}
