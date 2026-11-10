"""Provider id folding, builtin DeepSeek table, and optional custom list."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.harness import ModelErrorCategory, ModelGatewayError
from cdm_ir.vnext.credentials import (
    cdm_ir_home,
    has_dashscope_key,
    has_deepseek_key,
    key_ref_present,
    upsert_credential_slot,
)
from cdm_ir.vnext.http_provider import (
    BUILTIN_DEEPSEEK_IDS,
    BUILTIN_QWEN_IDS,
    BUILTIN_QWEN_ORDER,
    QWEN_DISPLAY_NAMES,
    QWEN_WIRE_MODELS,
    DeepSeekProvider,
    OpenAICompatibleProvider,
    fold_provider_name,
    validate_base_url,
)
from cdm_ir.vnext.transport import (
    annotate_catalog,
    canonical_provider_id,
    is_deepseek_model_name,
)


PROVIDERS_SCHEMA = "1.0.0"
_CUSTOM_ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
_SECRET_KEYS = frozenset({"api_key", "secret", "token", "authorization"})
RESERVED_PROVIDER_IDS = frozenset({
    "scripted",
    "cursor-cli",
    "codex-cli",
    "live",
    "deterministic",
    *BUILTIN_DEEPSEEK_IDS,
    *BUILTIN_QWEN_IDS,
})
CORE_PROVIDER_IDS = frozenset({"scripted", "cursor-cli", "codex-cli"})
BUILTIN_DEEPSEEK_ORDER = (
    "deepseek-chat",
    "deepseek-reasoner",
    "deepseek-v4-flash",
    "deepseek-v4-pro",
)
DEEPSEEK_DISPLAY_NAMES = {
    "deepseek-chat": "DeepSeek Chat（旧名，官方现名 deepseek-flash）",
    "deepseek-reasoner": "DeepSeek Reasoner",
    "deepseek-v4-flash": "DeepSeek V4.1 Flash",
    "deepseek-v4-pro": "DeepSeek V4 Pro",
}
# Catalogue id -> API model id where they differ (GET /models lists deepseek-flash, not deepseek-v4-flash).
DEEPSEEK_WIRE_MODELS = {
    "deepseek-v4-flash": "deepseek-flash",
}


def providers_path() -> Path:
    return cdm_ir_home() / "providers.json"


def _unknown(name: str) -> ModelGatewayError:
    return ModelGatewayError(
        ModelErrorCategory.PROVIDER_UNAVAILABLE,
        f"unknown provider: {name}",
        retryable=False,
        provider_code="provider-unknown",
    )


def _invalid(message: str, *, provider_code: str) -> ModelGatewayError:
    return ModelGatewayError(
        ModelErrorCategory.PROVIDER_UNAVAILABLE,
        message,
        retryable=False,
        provider_code=provider_code,
    )


def public_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Disk / settings shape. Never includes api_key or other secret fields."""

    return {
        "id": str(record["id"]),
        "display_name": str(record.get("display_name") or record["id"]),
        "base_url": str(record["base_url"]),
        "model": str(record.get("model") or record["id"]),
        "timeout_seconds": float(record.get("timeout_seconds") or 180.0),
        "api_key_ref": str(record.get("api_key_ref") or f"file:{record['id']}"),
        "kind": "openai_compat",
    }


def load_provider_records() -> dict[str, dict[str, Any]]:
    path = providers_path()
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    rows = payload.get("providers") if isinstance(payload, Mapping) else None
    if not isinstance(rows, list):
        return {}
    records: dict[str, dict[str, Any]] = {}
    for item in rows:
        if not isinstance(item, Mapping):
            continue
        try:
            record = _validated_custom(item)
        except ModelGatewayError:
            continue
        records[str(record["id"])] = record
    return records


def _validated_custom(item: Mapping[str, Any]) -> dict[str, Any]:
    provider_id = fold_provider_name(str(item.get("id") or ""))
    if not _CUSTOM_ID_RE.match(provider_id):
        raise _invalid(
            f"invalid provider id: {item.get('id') or ''}",
            provider_code="provider-id",
        )
    model = str(item.get("model") or provider_id).strip() or provider_id
    if provider_id in RESERVED_PROVIDER_IDS:
        deepseek_ok = provider_id in BUILTIN_DEEPSEEK_IDS and is_deepseek_model_name(model)
        qwen_ok = provider_id in BUILTIN_QWEN_IDS and "qwen" in fold_provider_name(model)
        if not deepseek_ok and not qwen_ok:
            raise _invalid(
                f"provider id collides with builtin: {provider_id}",
                provider_code="provider-reserved",
            )
    kind = str(item.get("kind") or "openai_compat").strip()
    if kind != "openai_compat":
        raise _invalid(
            "custom provider kind must be openai_compat",
            provider_code="provider-kind",
        )
    base_url = validate_base_url(str(item.get("base_url") or ""))
    raw_timeout = item.get("timeout_seconds")
    try:
        timeout = 180.0 if raw_timeout in (None, "") else float(raw_timeout)
    except (TypeError, ValueError) as error:
        raise _invalid("timeout_seconds must be a number", provider_code="provider-timeout") from error
    if timeout <= 0:
        raise _invalid("timeout_seconds must be positive", provider_code="provider-timeout")
    display = str(item.get("display_name") or provider_id).strip() or provider_id
    return {
        "id": provider_id,
        "display_name": display[:80],
        "base_url": base_url,
        "model": model,
        "timeout_seconds": timeout,
        "api_key_ref": str(item.get("api_key_ref") or f"file:{provider_id}"),
        "kind": "openai_compat",
    }


def _read_raw_payload() -> dict[str, Any]:
    path = providers_path()
    if not path.is_file():
        return {"schema_version": PROVIDERS_SCHEMA, "providers": []}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"schema_version": PROVIDERS_SCHEMA, "providers": []}
    if not isinstance(payload, Mapping):
        return {"schema_version": PROVIDERS_SCHEMA, "providers": []}
    raw = dict(payload)
    if not isinstance(raw.get("providers"), list):
        raw["providers"] = []
    raw["schema_version"] = str(raw.get("schema_version") or PROVIDERS_SCHEMA)
    return raw


def _write_payload(payload: Mapping[str, Any]) -> Path:
    path = providers_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "schema_version": PROVIDERS_SCHEMA,
        "providers": list(payload.get("providers") or []),
    }
    path.write_text(
        json.dumps(body, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def _row_id(item: Any) -> str:
    if not isinstance(item, Mapping):
        return ""
    return fold_provider_name(str(item.get("id") or ""))


def upsert_custom_provider(item: Mapping[str, Any]) -> dict[str, Any]:
    """Validate, optionally store a one-shot api_key, persist providers.json without secrets."""

    api_key = str(item.get("api_key") or "").strip()
    cleaned = {
        key: value
        for key, value in item.items()
        if str(key).strip().casefold() not in _SECRET_KEYS
    }
    record = _validated_custom(cleaned)
    if api_key:
        upsert_credential_slot(record["id"], api_key)
        record["api_key_ref"] = f"file:{record['id']}"
    public = public_record(record)
    payload = _read_raw_payload()
    rows = [row for row in payload["providers"] if _row_id(row) != public["id"]]
    rows.append(public)
    payload["providers"] = rows
    _write_payload(payload)
    return public


def delete_custom_provider(provider_id: str) -> dict[str, Any]:
    folded = fold_provider_name(provider_id)
    if not folded:
        raise _invalid("provider id is required", provider_code="provider-id")
    payload = _read_raw_payload()
    kept = [row for row in payload["providers"] if _row_id(row) != folded]
    if len(kept) == len(payload["providers"]):
        raise _unknown(provider_id)
    payload["providers"] = kept
    _write_payload(payload)
    return {"id": folded, "deleted": True}


def resolve_custom(name: str) -> OpenAICompatibleProvider | None:
    folded = fold_provider_name(name)
    record = load_provider_records().get(folded)
    if record is None:
        return None
    return OpenAICompatibleProvider.from_record(record)


def allowed_provider_ids() -> frozenset[str]:
    from cdm_ir.vnext.transport import PROVIDER_ALIASES

    return frozenset(
        CORE_PROVIDER_IDS
        | BUILTIN_DEEPSEEK_IDS
        | BUILTIN_QWEN_IDS
        | set(PROVIDER_ALIASES)
        | set(load_provider_records())
    )


def _cli_available(kind: str) -> bool:
    if kind == "cursor-cli":
        command = os.environ.get("CDM_LIVE_COMMAND", "").strip() or "cursor-agent"
    else:
        command = os.environ.get("CDM_CODEX_COMMAND", "").strip() or "codex"
    return shutil.which(command) is not None


def catalog_providers() -> list[dict[str, Any]]:
    """Selector list: builtin + custom. No keys, no api_key_ref."""

    rows: list[dict[str, Any]] = [
        {
            "id": "scripted",
            "display_name": "Scripted（演示）",
            "kind": "scripted",
            "available": True,
            "model": "scripted",
        },
        {
            "id": "cursor-cli",
            "display_name": "Cursor（cursor-agent）",
            "kind": "cli",
            "available": _cli_available("cursor-cli"),
            "model": os.environ.get("CDM_LIVE_MODEL", "").strip() or "cursor-grok-4.6-xhigh-fast",
        },
        {
            "id": "codex-cli",
            "display_name": "Codex（codex CLI）",
            "kind": "cli",
            "available": _cli_available("codex-cli"),
            "model": os.environ.get("CDM_CODEX_MODEL", "").strip() or None,
        },
    ]
    overrides = load_provider_records()
    dashscope_ok = has_dashscope_key()
    for provider_id in BUILTIN_QWEN_ORDER:
        if provider_id in overrides:
            continue
        rows.append({
            "id": provider_id,
            "display_name": QWEN_DISPLAY_NAMES[provider_id],
            "kind": "openai_compat",
            "available": dashscope_ok,
            "model": QWEN_WIRE_MODELS[provider_id],
        })
    deepseek_ok = has_deepseek_key()
    for provider_id in BUILTIN_DEEPSEEK_ORDER:
        if provider_id in overrides:
            continue
        rows.append({
            "id": provider_id,
            "display_name": DEEPSEEK_DISPLAY_NAMES[provider_id],
            "kind": "deepseek",
            "available": deepseek_ok,
            "model": DEEPSEEK_WIRE_MODELS.get(provider_id, provider_id),
        })
    for record in overrides.values():
        rows.append({
            "id": record["id"],
            "display_name": record["display_name"],
            "kind": "openai_compat",
            "available": key_ref_present(record["api_key_ref"]),
            "model": record["model"],
        })
    cleaned = [{key: value for key, value in row.items() if value is not None} for row in rows]
    return annotate_catalog(cleaned)


def health_providers() -> dict[str, bool]:
    return {str(row["id"]): bool(row["available"]) for row in catalog_providers()}


def resolve(name: str) -> Any:
    """Contract resolver. scripted → None. Unknown builtin-or-custom raises."""

    folded = canonical_provider_id(name)
    if folded == "scripted":
        return None
    from cdm_ir.vnext.live_provider import resolve_provider as live_resolve

    adapter = live_resolve(folded)
    if adapter is not None:
        return adapter
    raise _unknown(name)


def try_resolve(name: str) -> Any:
    """Adapter or None. scripted / unknown stay None so existing callers do not raise."""

    folded = canonical_provider_id(name)
    if folded in {"scripted", ""}:
        return None
    from cdm_ir.vnext import live_provider as live

    if folded in {"cursor-cli", "live"}:
        return live._cursor_from_env()
    if folded == "codex-cli":
        return live._codex_from_env()
    custom = resolve_custom(folded)
    if custom is not None:
        return custom
    if folded in BUILTIN_QWEN_IDS:
        timeout = live._env_timeout(live._ENV_TIMEOUT)
        return OpenAICompatibleProvider.dashscope_builtin(folded, timeout_seconds=timeout)
    if folded in BUILTIN_DEEPSEEK_IDS:
        timeout = live._env_timeout(live._ENV_TIMEOUT)
        return DeepSeekProvider.builtin(folded, timeout_seconds=timeout)
    return None


def provider_from_env() -> Any:
    kind = fold_provider_name(os.environ.get("CDM_LIVE_PROVIDER", ""))
    if not kind or kind == "scripted":
        return None
    return try_resolve(kind)


__all__ = [
    "BUILTIN_DEEPSEEK_IDS",
    "BUILTIN_QWEN_IDS",
    "CORE_PROVIDER_IDS",
    "RESERVED_PROVIDER_IDS",
    "allowed_provider_ids",
    "catalog_providers",
    "delete_custom_provider",
    "health_providers",
    "load_provider_records",
    "provider_from_env",
    "providers_path",
    "public_record",
    "resolve",
    "resolve_custom",
    "try_resolve",
    "upsert_custom_provider",
]
