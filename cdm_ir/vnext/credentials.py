"""Global API key store: env first, then ~/.cdm-ir/credentials.json (0600)."""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from typing import Any, Iterable, Mapping, MutableMapping

from cdm_ir.harness import ModelErrorCategory, ModelGatewayError


CREDENTIALS_SCHEMA = "1.0.0"
DEEPSEEK_ENV = "DEEPSEEK_API_KEY"
DEEPSEEK_SLOT = "deepseek"
DASHSCOPE_ENV = "DASHSCOPE_API_KEY"
DASHSCOPE_SLOT = "dashscope"
_BEARER_RE = re.compile(r"(?i)\bBearer\s+\S+")
_SLOT_RE = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
_KNOWN_SECRETS: set[str] = set()


def cdm_ir_home() -> Path:
    raw = os.environ.get("CDM_IR_HOME", "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".cdm-ir"


def credentials_path() -> Path:
    return cdm_ir_home() / "credentials.json"


ENDPOINT_VARIABLES = ("DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL_MAP")


def endpoints_path() -> Path:
    return cdm_ir_home() / "endpoints.json"


def load_endpoint_environment(environ: MutableMapping[str, str] | None = None) -> list[str]:
    """Copy this machine's model endpoint settings (``endpoints.json``: a DeepSeek gateway's
    ``DEEPSEEK_BASE_URL`` and ``DEEPSEEK_MODEL_MAP``) into ``environ`` where it does not set them
    already. Process entry points call it; library code only reads the variables. Returns the
    names it set."""

    target = os.environ if environ is None else environ
    path = endpoints_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(payload, Mapping):
        return []
    applied = []
    for name in ENDPOINT_VARIABLES:
        value = payload.get(name)
        if isinstance(value, str) and value.strip() and not str(target.get(name, "")).strip():
            target[name] = value.strip()
            applied.append(name)
    return applied


def fingerprint(secret: str) -> str:
    text = str(secret or "")
    return text[-4:] if len(text) >= 4 else ""


def remember_secret(secret: str) -> None:
    text = str(secret or "").strip()
    if text:
        _KNOWN_SECRETS.add(text)


def redact(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Replace known key literals and Bearer tokens. Never used as a decoder."""

    out = str(text or "")
    secrets = [item for item in (*_KNOWN_SECRETS, *extra_secrets) if item]
    secrets.sort(key=len, reverse=True)
    for secret in secrets:
        out = out.replace(secret, "***")
    return _BEARER_RE.sub("Bearer ***", out)


def _auth_error(message: str, *, provider_code: str) -> ModelGatewayError:
    return ModelGatewayError(
        ModelErrorCategory.AUTHENTICATION,
        redact(message),
        retryable=False,
        provider_code=provider_code,
    )


def _mode_bits(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _require_private_file(path: Path) -> None:
    mode = _mode_bits(path)
    if mode != 0o600:
        raise _auth_error(
            "credentials file permissions must be 0600",
            provider_code="credentials-perms",
        )


def load_credentials() -> dict[str, str]:
    """Return slot→key. Missing file is empty. World-readable file is refused."""

    path = credentials_path()
    if not path.is_file():
        return {}
    _require_private_file(path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise _auth_error(
            "credentials file is unreadable",
            provider_code="credentials-invalid",
        ) from error
    if not isinstance(payload, Mapping):
        raise _auth_error(
            "credentials file is unreadable",
            provider_code="credentials-invalid",
        )
    raw_keys = payload.get("keys")
    if not isinstance(raw_keys, Mapping):
        return {}
    keys: dict[str, str] = {}
    for slot, value in raw_keys.items():
        text = str(value or "").strip()
        if text:
            keys[str(slot)] = text
            remember_secret(text)
    return keys


def write_credentials(keys: Mapping[str, str], *, path: Path | None = None) -> Path:
    """Write credentials.json with 0600. Used by tests and the settings route."""

    target = path or credentials_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": CREDENTIALS_SCHEMA,
        "keys": {str(slot): str(value) for slot, value in keys.items() if str(value).strip()},
    }
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(target, flags, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.chmod(target, 0o600)
    for value in payload["keys"].values():
        remember_secret(value)
    return target


def _env_name_for_slot(slot: str) -> str:
    return "CDM_PROVIDER_KEY_" + str(slot).strip().upper().replace("-", "_")


def _file_slot_from_env_name(name: str) -> str:
    """CDM_MY_PROXY_API_KEY → my-proxy. Empty when the name is not that shape."""

    folded = str(name or "").strip().casefold().replace("_", "-")
    if folded.startswith("cdm-") and folded.endswith("-api-key"):
        return folded[4:-8]
    return ""


def _parse_ref(api_key_ref: str) -> tuple[str, str]:
    ref = str(api_key_ref or "").strip()
    if ref.startswith("env:"):
        return "env", ref[4:].strip()
    if ref.startswith("file:"):
        return "file", ref[5:].strip()
    raise _auth_error("unsupported api_key_ref", provider_code="credentials-ref")


def resolve_api_key(api_key_ref: str) -> str:
    """Env wins. File slot is next. DeepSeek shares DEEPSEEK_API_KEY / file:deepseek."""

    kind, name = _parse_ref(api_key_ref)
    if kind == "env":
        value = os.environ.get(name, "").strip()
        if value:
            remember_secret(value)
            return value
        if name == DEEPSEEK_ENV:
            return _file_key(DEEPSEEK_SLOT)
        if name == DASHSCOPE_ENV:
            return _file_key(DASHSCOPE_SLOT)
        raise _auth_error("DeepSeek API key missing", provider_code="deepseek-key-missing")

    if name == DEEPSEEK_SLOT:
        env_value = os.environ.get(DEEPSEEK_ENV, "").strip()
        if env_value:
            remember_secret(env_value)
            return env_value
    if name == DASHSCOPE_SLOT:
        env_value = os.environ.get(DASHSCOPE_ENV, "").strip()
        if env_value:
            remember_secret(env_value)
            return env_value
    slot_env = os.environ.get(_env_name_for_slot(name), "").strip()
    if slot_env:
        remember_secret(slot_env)
        return slot_env
    return _file_key(name)


def _file_key(slot: str) -> str:
    keys = load_credentials()
    value = str(keys.get(slot) or "").strip()
    if value:
        remember_secret(value)
        return value
    if slot == DASHSCOPE_SLOT:
        alt = str(keys.get("qwen38-max") or "").strip()
        if alt:
            remember_secret(alt)
            return alt
    if slot == DEEPSEEK_SLOT:
        raise _auth_error("DeepSeek API key missing", provider_code="deepseek-key-missing")
    raise _auth_error("DeepSeek API key missing", provider_code="provider-key-missing")


def has_deepseek_key() -> bool:
    """True when env or a readable 0600 file can supply the shared DeepSeek slot."""

    if os.environ.get(DEEPSEEK_ENV, "").strip():
        return True
    try:
        return bool(load_credentials().get(DEEPSEEK_SLOT))
    except ModelGatewayError:
        return False


def has_dashscope_key() -> bool:
    """True when env or credentials can supply DashScope / qwen38-max."""

    if os.environ.get(DASHSCOPE_ENV, "").strip():
        return True
    try:
        keys = load_credentials()
    except ModelGatewayError:
        return False
    return bool(keys.get(DASHSCOPE_SLOT) or keys.get("qwen38-max"))


def peek_secret(api_key_ref: str, *extra_slots: str) -> str:
    """Return a key for probing, or ''. Never raises. Tries env:/file:/bare env/slots."""

    candidates: list[str] = []
    ref = str(api_key_ref or "").strip()
    if ref:
        candidates.append(ref)
        if ":" not in ref:
            candidates.append(f"env:{ref}")
            folded = ref.casefold().replace("_", "-")
            if folded.startswith("cdm-"):
                folded = folded[4:]
            candidates.append(f"file:{folded}")
    for slot in extra_slots:
        name = str(slot or "").strip()
        if name:
            candidates.append(f"file:{name}")
            env_name = "CDM_PROVIDER_KEY_" + name.upper().replace("-", "_")
            candidates.append(f"env:{env_name}")
    seen: set[str] = set()
    for item in candidates:
        if not item or item in seen:
            continue
        seen.add(item)
        if item.startswith("env:") or item.startswith("file:"):
            try:
                value = resolve_api_key(item)
            except ModelGatewayError:
                value = ""
            if value:
                return value
            if item.startswith("env:"):
                derived = _file_slot_from_env_name(item[4:])
                if derived:
                    try:
                        value = resolve_api_key(f"file:{derived}")
                    except ModelGatewayError:
                        value = ""
                    if value:
                        return value
            continue
        env_value = os.environ.get(item, "").strip()
        if env_value:
            remember_secret(env_value)
            return env_value
    return ""


def slot_present(slot: str) -> bool:
    present, _fingerprint = peek_slot_fingerprint(slot)
    return present


def peek_slot_fingerprint(slot: str) -> tuple[bool, str]:
    """Return (present, last-4) without exposing the secret. Env wins."""

    name = str(slot or "").strip()
    if name == DEEPSEEK_SLOT:
        env_value = os.environ.get(DEEPSEEK_ENV, "").strip()
        if env_value:
            remember_secret(env_value)
            return True, fingerprint(env_value)
    slot_env = os.environ.get(_env_name_for_slot(name), "").strip()
    if slot_env:
        remember_secret(slot_env)
        return True, fingerprint(slot_env)
    try:
        value = str(load_credentials().get(name) or "").strip()
    except ModelGatewayError:
        return False, ""
    if value:
        return True, fingerprint(value)
    return False, ""


def key_ref_present(api_key_ref: str) -> bool:
    try:
        kind, name = _parse_ref(api_key_ref)
    except ModelGatewayError:
        return False
    if kind == "env":
        if os.environ.get(name, "").strip():
            return True
        if name == DEEPSEEK_ENV:
            return slot_present(DEEPSEEK_SLOT)
        return False
    return slot_present(name)


def list_credential_slots(extra_slots: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Public slot list: id / present / fingerprint. Never includes plaintext."""

    slots = {DEEPSEEK_SLOT}
    try:
        slots.update(load_credentials())
    except ModelGatewayError:
        pass
    for item in extra_slots:
        text = str(item or "").strip()
        if text:
            slots.add(text)
    rows: list[dict[str, Any]] = []
    for slot in sorted(slots):
        present, last4 = peek_slot_fingerprint(slot)
        rows.append({
            "id": slot,
            "present": present,
            "fingerprint": last4 if present else "",
        })
    return rows


def upsert_credential_slot(slot: str, api_key: str) -> dict[str, Any]:
    """Merge one slot into credentials.json (0600). Response never echoes the key."""

    folded = str(slot or "").strip().casefold()
    if not _SLOT_RE.match(folded):
        raise _auth_error("invalid credential slot", provider_code="credentials-slot")
    secret = str(api_key or "").strip()
    if not secret:
        raise _auth_error("api_key is required", provider_code="credentials-empty")
    existing = load_credentials()
    existing[folded] = secret
    write_credentials(existing)
    return {"slot": folded, "saved": True, "fingerprint": fingerprint(secret)}


__all__ = [
    "CREDENTIALS_SCHEMA",
    "ENDPOINT_VARIABLES",
    "DASHSCOPE_ENV",
    "DASHSCOPE_SLOT",
    "DEEPSEEK_ENV",
    "DEEPSEEK_SLOT",
    "cdm_ir_home",
    "credentials_path",
    "endpoints_path",
    "fingerprint",
    "has_dashscope_key",
    "has_deepseek_key",
    "key_ref_present",
    "list_credential_slots",
    "load_credentials",
    "load_endpoint_environment",
    "peek_secret",
    "peek_slot_fingerprint",
    "redact",
    "remember_secret",
    "resolve_api_key",
    "slot_present",
    "upsert_credential_slot",
    "write_credentials",
]
