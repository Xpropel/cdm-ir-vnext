"""Session ledger projection and ProjectRuntime workers."""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from cdm_ir.deterministic import get as get_playbook
from cdm_ir.deterministic import list_playbooks
from cdm_ir.harness import (
    EventType,
    RequestHeader,
    SessionEvent,
    SessionEventStore,
    SkillRegistry,
    restore_capability_id,
)
from cdm_ir.kernel import RecordScope
from cdm_ir.vnext.logging_setup import emit_trace, trace_enabled
from cdm_ir.vnext.runtime import ProjectRuntime

from cdm_ir.vnext.dsh_host import DshHostClient, DshHostError, load_dsh_host_record

from .catalog import check_token, get_sheet, load_workspace, project_root
from .display import DisplayHub
from .errors import BridgeError
from .leaks import called_name, clean_events, is_nudge, leak_start, nudge, strip_leak
from .pick_context import (
    CONTEXT_OPENING_RE,
    PLAN_WORD,
    strip_injected_context,
    title_without_injected_context,
    with_pick_context,
)

logger = logging.getLogger(__name__)

_WIRE_NAME_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")
_WIRE_NAMES: dict[str, str] = {}
_WIRE_NAMES_LOCK = threading.Lock()

STRUCTURE_SKILLS = (
    "constitution.grounded",
    "discipline.structure",
    "drawing.structure_plan",
    "task.axis_analysis",
)
ARCHITECTURE_SKILLS = (
    "constitution.grounded",
    "discipline.architecture",
    "task.architecture_opening",
)
STRUCTURE_OBJECTS = ("axis",)
ARCHITECTURE_OBJECTS = ("Opening", "Door", "Window")
STRUCTURE_PLAN_CHECK_SKILLS = (
    "constitution.grounded",
    "discipline.structure",
    "drawing.structure_plan",
    "task.plan_check",
)
EMPTY_FACT_REF = "desktop:empty-context"
DESKTOP_INDEX = "desktop-index.jsonl"
CHAT_KIND = "chat"
TITLE_NEW = "新对话"
TITLE_CHARS = 40
# Whole-turn wall clock. Thinking max ran the same realistic turn ~1.5x slower than the
# previous server-default effort (98 s vs 64 s), so the old 600 s headroom scales to 900 s.
DEFAULT_SESSION_TIMEOUT = 900
KERNEL_LEGACY = "legacy"
KERNEL_DSH = "dsh"
AGENT_PRESET_DRAWING = "drawing"
DSH_UNAVAILABLE_MESSAGE = (
    "Cadh 侧车不可达。旧版 Supervisor 对话已退役。"
    "请先启动 Python 桥，再启动 Cadh 侧车 "
    "(python -m cdm_ir.vnext.server，然后 node desktop/dsh/scripts/start-host.mjs) "
    "后重试创建会话。"
)
AGENT_PRESET_AXIS = "drawing-axis"
KNOWN_AGENT_PRESETS = frozenset({AGENT_PRESET_DRAWING, AGENT_PRESET_AXIS})
TIMEOUT_MIN = 15
TIMEOUT_MAX = 900
HISTORY_PAGE_SIZE = 200
HISTORY_MAX_PAGES = 20
LIVE_DSH_KINDS = frozenset({
    "user/message",
    "assistant/chunk",
    "assistant/message",
    "tool/call",
    "tool/result",
})
def allowed_session_providers() -> frozenset[str]:
    from cdm_ir.vnext.provider_registry import allowed_provider_ids

    return allowed_provider_ids()
SUMMARY_FIELDS = (
    "session_id",
    "project_id",
    "drawing_id",
    "region_id",
    "title",
    "first_message",
    "created_at",
    "updated_at",
    "provider",
    "kind",
    "status",
    "turn_count",
)


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def unique_session_stamp() -> str:
    now = datetime.now(timezone.utc)
    millis = now.strftime("%Y%m%dT%H%M%S") + f"{now.microsecond // 1000:03d}Z"
    return f"{millis}-{secrets.token_hex(3)}"


def allocate_session_id(prefix: str, existing: Mapping[str, Any] | None = None) -> str:
    taken = existing if existing is not None else {}
    for _ in range(16):
        candidate = f"{prefix}:{unique_session_stamp()}"
        if candidate not in taken:
            return candidate
    raise RuntimeError("session id allocation exhausted")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def readable_title(value: Any) -> Any:
    """A title or first message without a context line glued to its front.

    Titles saved before ``clip_title`` dropped the context lines still carry
    them; any other value passes through untouched.
    """

    if isinstance(value, str) and CONTEXT_OPENING_RE.match(value.strip()):
        return title_without_injected_context(value)
    return value


def clip_title(text: str) -> str:
    return readable_title("".join(strip_injected_context(str(text or "")).splitlines()))[:TITLE_CHARS]


def resolve_agent_preset(value: Any) -> str:
    raw = str(value or "").strip() or AGENT_PRESET_DRAWING
    if raw not in KNOWN_AGENT_PRESETS:
        raise BridgeError("bad_request", f"unsupported agent_preset: {raw}")
    return raw


def normalize_provider(name: Any) -> str:
    raw = str(name or "scripted").strip() or "scripted"
    folded = raw.casefold().replace("_", "-")
    if folded == "live":
        return "cursor-cli"
    if folded in allowed_session_providers():
        return folded
    raise BridgeError("bad_request", f"unsupported provider: {raw}")


def parse_timeout_seconds(value: Any, *, required: bool = False) -> int | None:
    if value is None or value == "":
        if required:
            raise BridgeError("bad_request", "timeout_seconds is required")
        return None
    not_integer = f"timeout_seconds must be an integer {TIMEOUT_MIN}-{TIMEOUT_MAX}"
    if isinstance(value, bool):
        raise BridgeError("bad_request", not_integer)
    number: int
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if not value.is_integer():
            raise BridgeError("bad_request", not_integer)
        number = int(value)
    elif isinstance(value, str) and value.strip().lstrip("-").isdigit():
        number = int(value.strip())
    else:
        raise BridgeError("bad_request", not_integer)
    if number < TIMEOUT_MIN or number > TIMEOUT_MAX:
        raise BridgeError("bad_request", f"timeout_seconds must be {TIMEOUT_MIN}-{TIMEOUT_MAX}")
    return number


def _ref_tail(value: Any, prefix: str) -> str:
    text = str(value or "").strip()
    if text.startswith(prefix):
        return text[len(prefix):]
    return text


def _public_summary(row: Mapping[str, Any]) -> dict[str, Any]:
    summary = {key: row.get(key) for key in SUMMARY_FIELDS}
    for key in ("title", "first_message"):
        summary[key] = readable_title(summary[key])
    return summary


def env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().casefold() in {"1", "true", "yes", "on"}


KNOWN_REASONING_EFFORTS = frozenset({"off", "minimal", "low", "medium", "high", "xhigh", "max"})


def parse_reasoning_effort(value: Any) -> str | None:
    if value is None:
        return None
    raw = str(value).strip().casefold()
    if not raw or raw == "default":
        return None
    if raw in KNOWN_REASONING_EFFORTS:
        return raw
    raise BridgeError("bad_request", f"unsupported reasoning_effort: {value}")


def dsh_model_selection(provider: str) -> tuple[str, str]:
    from cdm_ir.vnext.http_provider import deepseek_wire_model

    folded = str(provider or "").strip() or "scripted"
    if folded == "bailian-deepseek":
        # 阿里云百炼托管路由；wire 模型 id 由 DEEPSEEK_MODEL_MAP 映射。
        return "bailian-deepseek", deepseek_wire_model("deepseek-flash")
    if folded == "bailian-qwen":
        return "bailian-qwen", "qwen4-max"
    if folded == "deepseek-v4-flash":
        # DeepSeek 官方 V4.1 Flash（llm-pi-ai 路由，直连 https://api.deepseek.com，支持 5 档思考强度）。
        return "deepseek-v4-flash", "deepseek-flash"
    if folded == "deepseek-v4-pro":
        # DeepSeek 官方 V4 Pro（llm-pi-ai 路由，直连 https://api.deepseek.com，支持 5 档思考强度）。
        return "deepseek-v4-pro", "deepseek-v4-pro"
    if folded == "deepseek-chat":
        return "deepseek-official", deepseek_wire_model("deepseek-chat")
    if folded == "deepseek-reasoner":
        return "deepseek-official", deepseek_wire_model("deepseek-reasoner")
    if folded in {"qwen3.8-max", "qwen"}:
        return "qwen38-max", "qwen3.8-max"
    from cdm_ir.vnext.http_provider import BUILTIN_QWEN_IDS, QWEN_WIRE_MODELS

    if folded in BUILTIN_QWEN_IDS:
        return folded, QWEN_WIRE_MODELS[folded]
    return folded, folded


def skill_list() -> list[dict[str, Any]]:
    return [
        {
            "skill_id": spec.skill_id,
            "version": spec.version,
            "layer": spec.layer.value,
            "title": spec.title,
            "applies_to": dict(spec.applies_to),
        }
        for spec in SkillRegistry.builtin().list()
    ]


def playbook_list() -> dict[str, Any]:
    return {
        "playbooks": [
            {
                "id": item.playbook_id,
                "version": item.version,
                "title": item.title,
                "default_skill_ids": list(item.default_skill_ids),
            }
            for item in list_playbooks()
        ]
    }


def _compose_skills(skill_ids: tuple[str, ...]) -> Any:
    registry = SkillRegistry.builtin()
    try:
        return registry.compose(skill_ids)
    except KeyError as error:
        raise BridgeError("unknown_skill", str(error)) from error
    except ValueError as error:
        raise BridgeError("bad_request", str(error)) from error


def _default_skills(disciplines: list[str]) -> tuple[str, ...]:
    if "architecture" in disciplines and "structure" not in disciplines:
        return ARCHITECTURE_SKILLS
    return STRUCTURE_SKILLS


def _default_objects(disciplines: list[str]) -> tuple[str, ...]:
    if "architecture" in disciplines and "structure" not in disciplines:
        return ARCHITECTURE_OBJECTS
    return STRUCTURE_OBJECTS


def ensure_runtime(
    *,
    projects_root: Path,
    outputs_dir: Path,
    project_id: str,
    import_ground: bool = False,
    defer_building_model_import: bool = False,
) -> ProjectRuntime:
    check_token(project_id, kind="project_id")
    readonly = project_root(outputs_dir, project_id)
    root = (projects_root / project_id).expanduser().resolve()
    if not root.is_relative_to(projects_root.expanduser().resolve()):
        raise BridgeError("path_escape", "runtime root escaped desktop-projects")
    project_ref = f"project:{project_id}"
    if (root / "project.json").is_file():
        runtime = ProjectRuntime.open(root)
    else:
        runtime = ProjectRuntime.initialize(root, project_ref)
    runtime.layout.ensure_space()
    _anchor_isolated_git(root)
    runtime.set_compiler_outputs_ref(
        readonly, auto_import=not defer_building_model_import
    )
    # A background plan intake on an earlier runtime for this project may
    # still be appending; the lock is per project root, not per instance.
    with runtime.ground_lock():
        if not runtime.layout.ground.is_file():
            runtime.layout.ground.parent.mkdir(parents=True, exist_ok=True)
            runtime.layout.ground.touch()
        if import_ground:
            runtime.import_ground(readonly)
            runtime.refresh_ground_index()
        elif not runtime.layout.ground_index.is_file():
            runtime.refresh_ground_index()
    return runtime


def _anchor_isolated_git(root: Path) -> None:
    """Stop skill-filesystem from walking up to the repo `.git` (bug 2)."""

    marker = root / ".git"
    if marker.exists():
        return
    marker.write_text("gitdir: /dev/null\n", encoding="utf-8")


def capability_disposition(registry: Any, capability_id: str) -> str:
    """Derive llm | admin | internal for the capabilities catalog.

    constitution.grounded 52-list members that are not admin/internal are llm.
    Registry disposition wins for admin/internal (parser-pack, ground index,
    deterministic internals).
    """

    from cdm_ir.capabilities.catalog import CONSTITUTION_CAPABILITY_IDS

    raw = str(registry.disposition(capability_id) or "").strip() or "llm"
    if raw in {"admin", "internal"}:
        return raw
    if capability_id in CONSTITUTION_CAPABILITY_IDS:
        return "llm"
    return raw if raw in {"llm", "admin", "internal"} else "internal"


def load_l2_hint(capability_id: str) -> str:
    from cdm_ir.skills.tool_cards import HINTS_DIR

    if any(token in capability_id for token in ("/", "\\", "..")):
        return ""
    path = HINTS_DIR / f"{capability_id}.md"
    if not path.is_file():
        return ""
    try:
        if path.resolve().parent != HINTS_DIR.resolve():
            return ""
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def capability_rows(runtime: ProjectRuntime) -> list[dict[str, Any]]:
    from cdm_ir.vnext.desktop_bridge.capabilities_dump import http_capability_rows

    return http_capability_rows(runtime.capability_registry())


def authoritative_capability_rows() -> list[dict[str, Any]]:
    """Project-free catalog rows: the same registry the dump fixture is exported from."""

    from cdm_ir.vnext.desktop_bridge.capabilities_dump import (
        authoritative_registry,
        http_capability_rows,
    )

    return http_capability_rows(authoritative_registry())


def browse_objects(runtime: ProjectRuntime) -> list[dict[str, Any]]:
    return [item.to_dict() for item in runtime.views.browse_objects()]


def _capability_registry(runtime: ProjectRuntime, display_port: Any | None) -> Any:
    if isinstance(runtime, ProjectRuntime):
        return runtime.tool_registry(display_port)
    method = runtime.capability_registry
    try:
        import inspect
        params = inspect.signature(method).parameters
    except (TypeError, ValueError):
        return method()
    kwargs: dict[str, Any] = {}
    if "display_port" in params:
        kwargs["display_port"] = display_port
    if "intake_port" in params:
        getter = getattr(runtime, "intake_port", None)
        if callable(getter):
            kwargs["intake_port"] = getter()
    if kwargs:
        return method(**kwargs)
    return method()


@dataclass
class TurnRecord:
    turn_id: str
    text: str
    status: str = "running"
    answer: str = ""
    citations: list[str] = field(default_factory=list)
    stop_reason: str | None = None
    answer_kind: str | None = None


@dataclass
class SessionState:
    session_id: str
    project_id: str
    drawing_id: str
    region_id: str | None
    sheet_ref: str | None
    disciplines: list[str]
    skill_ids: tuple[str, ...]
    allowed_object_types: tuple[str, ...]
    provider: str
    runtime_root: Path
    project_ref: str
    status: str = "idle"
    stop_reason: str | None = None
    kind: str = "chat"
    playbook_id: str | None = None
    playbook_result: dict[str, Any] | None = None
    timeout_seconds: int = DEFAULT_SESSION_TIMEOUT
    title: str = TITLE_NEW
    first_message: str | None = None
    created_at: str = ""
    updated_at: str = ""
    turns: list[TurnRecord] = field(default_factory=list)
    # Turns posted before this bridge process: dsh keeps them, the index keeps their count.
    turn_base: int = 0
    busy: bool = False
    kernel: str = KERNEL_DSH
    dsh_session_id: str | None = None
    agent_preset: str = AGENT_PRESET_DRAWING
    # Route last applied with selectModel, and the host process it was applied in.
    dsh_model: tuple[str, str] | None = None
    dsh_reasoning_effort: str | None = None
    dsh_host_identity: str | None = None
    requested_reasoning_effort: str | None = None
    reasoning_effort: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)
    cancel_pending: bool = False
    awaiting_turn_end: bool = False
    prompt_started_at: float | None = None
    timeout_timer: threading.Timer | None = field(default=None, repr=False, compare=False)
    # The turn whose answer was a tool call written as text and got the one nudge (leaks.nudge),
    # and the history head when it was sent: the session runs until a turn ends after it.
    leak_nudged: str | None = None
    nudge_after_seq: int | None = None


def _event_type(event: SessionEvent) -> str:
    value = event.event_type
    return value.value if isinstance(value, EventType) else str(value)


def _tool_output(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    result = payload.get("tool_result")
    if not isinstance(result, Mapping):
        return {}
    output = result.get("output")
    if not isinstance(output, Mapping):
        return {}
    nested = output.get("result")
    if isinstance(nested, Mapping):
        return nested
    return output


def _collect_refs(*groups: Any) -> list[str]:
    seen: set[str] = set()
    values: list[str] = []
    for raw in groups:
        if not isinstance(raw, (list, tuple)):
            continue
        for item in raw:
            text = str(item).strip()
            if text and text not in seen:
                seen.add(text)
                values.append(text)
    return values


def _emitted_refs(payload: Mapping[str, Any]) -> list[str]:
    result = payload.get("tool_result")
    if not isinstance(result, Mapping):
        return []
    output = result.get("output")
    if not isinstance(output, Mapping):
        return []
    nested = output.get("result") if isinstance(output.get("result"), Mapping) else {}
    return _collect_refs(
        result.get("cite_ref"),
        output.get("cite_ref"),
        output.get("emitted_fact_refs"),
        output.get("opened_refs"),
        nested.get("cite_ref") if isinstance(nested, Mapping) else None,
        nested.get("emitted_fact_refs") if isinstance(nested, Mapping) else None,
        nested.get("opened_refs") if isinstance(nested, Mapping) else None,
    )


def _display_notice(event: SessionEvent, card: Mapping[str, Any], payload: Mapping[str, Any]) -> dict[str, Any] | None:
    capability_id = str(card.get("capability_id") or "")
    if capability_id not in {"ui.show_sheet", "ui.show_scene", "ui.show_plan_check"}:
        return None
    output = _tool_output(payload)
    status = str(output.get("status") or "")
    data = output.get("data") if isinstance(output.get("data"), Mapping) else {}
    command = output.get("command") if isinstance(output.get("command"), Mapping) else {}
    if not command and isinstance(data.get("command"), Mapping):
        command = data["command"]
    request_id = str(output.get("request_id") or command.get("request_id") or "")
    if capability_id == "ui.show_plan_check":
        if status not in {"ok", "empty", "truncated"}:
            return None
        state = data.get("display_state") if isinstance(data.get("display_state"), Mapping) else {}
        count = int(state.get("finding_count") or 0)
        delivered = state.get("delivered")
        if delivered is None:
            delivered = "frontend_not_connected" not in (output.get("warnings") or [])
        text = (
            f"已生成核对结果 {count} 条，待界面连接后显示"
            if delivered is False
            else f"已在方案页核对区列出 {count} 条"
        )
        return {
            "kind": "display_notice",
            "turn_id": event.turn_id,
            "call_id": str(card.get("call_id") or ""),
            "request_id": request_id,
            "text": text,
            "sequence": event.sequence,
        }
    drawing_id = str(command.get("drawing_id") or "").strip()
    title = str(command.get("resolved_title") or "").strip()
    region_id = str(command.get("region_id") or "").strip()
    view_mode = str(command.get("view_mode") or "").strip()
    if capability_id == "ui.show_scene":
        if status == "accepted":
            text = f"已切到 {title or '当前'} 场景"
        elif status in {"blocked", "unavailable"}:
            code = str(output.get("reason_code") or "scope_shard_missing")
            text = f"未能打开 3D 场景…（{code}）"
        else:
            return None
    elif status == "accepted":
        if view_mode == "3d":
            text = "已为你切换到 3D 视图"
        else:
            head = " ".join(part for part in (drawing_id, title) if part)
            text = f"已为你打开 {head}" if head else "已为你打开图纸"
            if region_id:
                text += f" · {region_id}"
    elif status == "blocked":
        code = str(output.get("reason_code") or "frontend_not_connected")
        target = drawing_id or "图纸"
        text = f"未能打开 {target}…（{code}）"
    else:
        return None
    return {
        "kind": "display_notice",
        "turn_id": event.turn_id,
        "call_id": str(card.get("call_id") or ""),
        "request_id": request_id,
        "text": text,
        "sequence": event.sequence,
    }


def project_chat_items(session: SessionState, events: list[SessionEvent]) -> list[dict[str, Any]]:
    cards: dict[str, dict[str, Any]] = {}
    card_order: list[str] = []
    notices: dict[str, dict[str, Any]] = {}
    systems: list[dict[str, Any]] = []
    for event in events:
        kind = _event_type(event)
        payload = event.payload if isinstance(event.payload, Mapping) else {}
        if kind == "tool_call":
            call = payload.get("tool_call") if isinstance(payload.get("tool_call"), Mapping) else {}
            call_id = str(call.get("call_id") or "")
            if not call_id:
                continue
            cards[call_id] = {
                "kind": "tool_card",
                "turn_id": event.turn_id,
                "call_id": call_id,
                "capability_id": str(call.get("tool_name") or ""),
                "status": "running",
                "emitted_refs": [],
                "ledger_badge": None,
                "sequence": event.sequence,
            }
            if call_id not in card_order:
                card_order.append(call_id)
        elif kind == "tool_result":
            result = payload.get("tool_result") if isinstance(payload.get("tool_result"), Mapping) else {}
            call_id = str(result.get("call_id") or "")
            card = cards.get(call_id)
            if card is None:
                continue
            card["status"] = "ok" if result.get("ok") else "failed"
            card["emitted_refs"] = _emitted_refs(payload)
            card["sequence"] = event.sequence
            notice = _display_notice(event, card, payload)
            if notice is not None:
                notices[call_id] = notice
        elif kind == "draft_created":
            for call_id in reversed(card_order):
                if cards[call_id]["turn_id"] == event.turn_id:
                    cards[call_id]["ledger_badge"] = "draft"
                    break
        elif kind == "decision":
            outcome = str(payload.get("outcome") or "").strip()
            badge = outcome if outcome in {"provisional", "rejected"} else (outcome or None)
            for call_id in reversed(card_order):
                if cards[call_id]["turn_id"] == event.turn_id:
                    cards[call_id]["ledger_badge"] = badge
                    break
        elif kind == "commit":
            for call_id in reversed(card_order):
                if cards[call_id]["turn_id"] == event.turn_id:
                    cards[call_id]["ledger_badge"] = "committed"
                    break
        elif kind == "error":
            systems.append({
                "kind": "system",
                "turn_id": event.turn_id,
                "text": str(payload.get("message") or payload.get("category") or "error"),
                "sequence": event.sequence,
            })
    items: list[dict[str, Any]] = []
    for turn in session.turns:
        items.append({"kind": "user", "turn_id": turn.turn_id, "text": turn.text})
        for call_id in card_order:
            card = cards[call_id]
            if card["turn_id"] == turn.turn_id:
                items.append(dict(card))
                notice = notices.get(call_id)
                if notice is not None:
                    items.append(dict(notice))
        for system in systems:
            if system["turn_id"] == turn.turn_id:
                items.append(system)
        if turn.status != "running" or turn.answer:
            item = {
                "kind": "assistant",
                "turn_id": turn.turn_id,
                "text": turn.answer,
                "citations": list(turn.citations),
                "stop_reason": turn.stop_reason,
            }
            if turn.answer_kind:
                item["answer_kind"] = turn.answer_kind
            items.append(item)
    return items


def _dsh_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, (list, tuple)):
        return ""
    parts: list[str] = []
    for block in content:
        if not isinstance(block, Mapping):
            continue
        kind = str(block.get("type") or "")
        if kind == "text":
            parts.append(str(block.get("text") or ""))
        elif kind == "tool-result":
            parts.append(_dsh_content_text(block.get("content")))
    return "".join(parts)


def _dsh_nested_message(data: Mapping[str, Any]) -> Mapping[str, Any]:
    message = data.get("message")
    return message if isinstance(message, Mapping) else {}


def _dsh_message_text(data: Mapping[str, Any]) -> str:
    nested = _dsh_nested_message(data)
    if nested:
        return _dsh_content_text(nested.get("content"))
    return _dsh_content_text(data.get("content"))


def _dsh_call_id(data: Mapping[str, Any]) -> str:
    for key in ("callId", "call_id"):
        value = data.get(key)
        if value:
            return str(value)
    nested = _dsh_nested_message(data)
    source = nested.get("source") if isinstance(nested.get("source"), Mapping) else {}
    for key in ("callId", "call_id"):
        value = source.get(key)
        if value:
            return str(value)
    content = nested.get("content")
    if isinstance(content, (list, tuple)) and content:
        block = content[0]
        if isinstance(block, Mapping):
            for key in ("toolCallId", "callId", "call_id"):
                value = block.get(key)
                if value:
                    return str(value)
    return ""


def _dsh_tool_is_error(data: Mapping[str, Any]) -> bool:
    if "isError" in data:
        return bool(data.get("isError"))
    if isinstance(data.get("error"), Mapping) and data.get("error"):
        return True
    nested = _dsh_nested_message(data)
    content = nested.get("content")
    if isinstance(content, (list, tuple)):
        for block in content:
            if isinstance(block, Mapping) and block.get("isError"):
                return True
    return False


_CARD_ENVELOPE_STATUSES = {
    "empty": "empty",
    "blocked": "blocked",
    "unavailable": "blocked",
    "error": "error",
}


def _dsh_tool_result_text(data: Mapping[str, Any]) -> str:
    nested = _dsh_nested_message(data)
    if nested:
        return _dsh_content_text(nested.get("content"))
    return _dsh_content_text(data.get("content"))


def _parse_tool_result_object(text: str) -> dict[str, Any] | None:
    trimmed = (text or "").strip()
    if not trimmed:
        return None
    try:
        parsed = json.loads(trimmed)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    start = trimmed.find("{")
    if start < 0:
        return None
    try:
        parsed = json.loads(trimmed[start:])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _is_tool_envelope_row(row: Mapping[str, Any]) -> bool:
    if not isinstance(row.get("status"), str):
        return False
    return (
        "summary" in row
        or "capability_id" in row
        or "data" in row
        or "error" in row
        or "ok" in row
    )


def _dsh_tool_card_status(data: Mapping[str, Any]) -> str:
    """Map tool/result onto chat_items status without collapsing empty to ok.

    Transport isError stays ``failed``. Capability envelopes keep empty/blocked/
    error so API consumers can assert R10 without reading dshEvents.
    """

    if _dsh_tool_is_error(data):
        return "failed"
    row = _parse_tool_result_object(_dsh_tool_result_text(data))
    if row is None or not _is_tool_envelope_row(row):
        return "ok"
    status = str(row.get("status") or "").strip().lower()
    mapped = _CARD_ENVELOPE_STATUSES.get(status)
    if mapped:
        return mapped
    inner = row.get("data") if isinstance(row.get("data"), Mapping) else {}
    inner_status = str(inner.get("status") or inner.get("view_status") or "").strip().lower()
    if inner_status in {"blocked", "unavailable"}:
        return "blocked"
    if row.get("ok") is False:
        return "error"
    return "ok"


def _dsh_event_payload(item: Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(item.get("event"), Mapping):
        return dict(item["event"])
    return dict(item)


def project_dsh_session_events(
    history_entries: list[Mapping[str, Any]],
    *,
    after_sequence: int = 0,
) -> list[dict[str, Any]]:
    """Unwrap session.history rows into native dsh SessionEvent objects.

    Additive raw projection for the desktop renderer. Keeps type/seq/time/data
    (reasoning-delta, tool-call arguments, assistant/chunk), with tool calls the
    model wrote as answer text cut out and the bridge's nudge marked as its own
    (``leaks.clean_events``). Does not change chat_items. after_sequence filters
    by event.seq when present.
    """

    events: list[dict[str, Any]] = []
    cleaned = clean_events((_dsh_event_payload(raw) for raw in history_entries), _dsh_message_text, _known_tool)
    for event in cleaned:
        seq = event.get("seq")
        if isinstance(seq, int):
            if seq <= after_sequence:
                continue
        elif after_sequence > 0:
            continue
        events.append(event)
    return events


def _dsh_turn_id(data: Mapping[str, Any], fallback: str = "turn-1") -> str:
    turn = data.get("turn")
    if isinstance(turn, int) and turn > 0:
        return f"turn-{turn}"
    if isinstance(turn, str) and turn.strip():
        return turn if turn.startswith("turn-") else f"turn-{turn}"
    return fallback


_RUNTIME_CONTEXT_PLUGIN = "@deepseek-ai/dsh-system-prompt"
_RUNTIME_CONTEXT_MARKERS = (
    "Current runtime context.",
    "This snapshot supersedes earlier runtime-context",
    "runtime-context snapshot",
)


def _dsh_source(data: Mapping[str, Any]) -> Mapping[str, Any]:
    for container in (data, _dsh_nested_message(data)):
        source = container.get("source")
        if isinstance(source, Mapping):
            return source
    return {}


def is_runtime_context_user_message(data: Mapping[str, Any]) -> bool:
    """dsh injects sandbox/approval snapshots as user/message; hide them in chat,
    and the bridge's own nudge (``leaks.nudge``) with them."""

    source = _dsh_source(data)
    kind = str(source.get("kind") or "").strip()
    plugin = str(source.get("plugin") or "").strip()
    form = str(source.get("form") or "").strip()
    if kind == "plugin" and (plugin == _RUNTIME_CONTEXT_PLUGIN or form == "snapshot"):
        return True
    if kind and kind != "user":
        return True
    text = _dsh_message_text(data)
    return is_nudge(text) or any(marker in text for marker in _RUNTIME_CONTEXT_MARKERS)


def _known_tool(name: str) -> bool:
    ids = _wire_name_ids()
    return name in ids or name in ids.values()


def leaked_answer(history_entries: list[Mapping[str, Any]]) -> str | None:
    """The session's closing answer (the last assistant message with no tool call or user message
    after it) when it is a tool call written as text (``leaks.leak_start``); None otherwise."""

    last: Mapping[str, Any] | None = None
    for raw in history_entries:
        event = _dsh_event_payload(raw)
        kind = str(event.get("type") or "")
        data = event.get("data") if isinstance(event.get("data"), Mapping) else {}
        if kind == "assistant/message":
            last = data
        elif kind == "tool/call" or (kind == "user/message" and not is_runtime_context_user_message(data)):
            last = None
    if last is None:
        return None
    text = _dsh_message_text(last)
    return text if leak_start(text, _known_tool) is not None else None


def _dsh_tool_name(data: Mapping[str, Any]) -> str:
    for container in (data, _dsh_nested_message(data)):
        for key in ("name", "toolName", "tool_name"):
            value = container.get(key)
            if value:
                return capability_id_from_tool_name(str(value))
        source = container.get("source")
        if isinstance(source, Mapping):
            for key in ("name", "toolName"):
                value = source.get(key)
                if value:
                    return capability_id_from_tool_name(str(value))
    return ""


def dsh_wire_name(capability_id: str) -> str:
    """Python mirror of cad-tools ``sanitizeToolName``."""

    return _WIRE_NAME_UNSAFE.sub("_", str(capability_id))


def capability_id_from_tool_name(name: str) -> str:
    """DSH wire name (``review_findings_record``) → registered dotted capability id."""

    raw = restore_capability_id(str(name or ""))
    if not raw or "." in raw:
        return raw
    return _wire_name_ids().get(raw, raw)


def _wire_name_ids() -> dict[str, str]:
    with _WIRE_NAMES_LOCK:
        if _WIRE_NAMES:
            return _WIRE_NAMES
        from cdm_ir.vnext.desktop_bridge.capabilities_dump import authoritative_registry

        try:
            specs = authoritative_registry().specs()
        except Exception:
            logger.warning("capability registry unavailable for DSH tool names", exc_info=True)
            return {}
        for spec in specs:
            _WIRE_NAMES.setdefault(dsh_wire_name(spec.capability_id), spec.capability_id)
        return _WIRE_NAMES


def _dsh_tool_arguments(data: Mapping[str, Any]) -> Any:
    for container in (data, _dsh_nested_message(data)):
        if "arguments" in container:
            return container.get("arguments")
    return None


def _ensure_dsh_tool_card(
    items: list[dict[str, Any]],
    cards: dict[str, dict[str, Any]],
    *,
    call_id: str,
    turn_id: str,
    seq: int,
    data: Mapping[str, Any],
) -> dict[str, Any]:
    card = cards.get(call_id)
    if card is None:
        arguments = _dsh_tool_arguments(data)
        card = {
            "kind": "tool_card",
            "turn_id": turn_id,
            "call_id": call_id,
            "capability_id": _dsh_tool_name(data),
            "status": "running",
            "emitted_refs": [],
            "ledger_badge": None,
            "sequence": seq,
        }
        if arguments is not None:
            card["arguments"] = arguments
        cards[call_id] = card
        items.append(card)
    elif not card.get("capability_id"):
        card["capability_id"] = _dsh_tool_name(data)
    return card


def project_dsh_chat_items(
    session: SessionState,
    history_entries: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Project dsh session.history events into the desktop chat_items contract."""

    items: list[dict[str, Any]] = []
    cards: dict[str, dict[str, Any]] = {}
    pending_assistant: dict[str, str] = {}
    finalized_assistant: set[str] = set()
    for raw in history_entries:
        event = _dsh_event_payload(raw)
        kind = str(event.get("type") or "")
        data = event.get("data") if isinstance(event.get("data"), Mapping) else {}
        seq = event.get("seq") if isinstance(event.get("seq"), int) else 0
        turn_id = _dsh_turn_id(data)
        if kind == "user/message":
            if is_runtime_context_user_message(data):
                continue
            items.append({
                "kind": "user",
                "turn_id": turn_id,
                "text": _dsh_message_text(data),
            })
        elif kind == "assistant/chunk":
            chunk = data.get("chunk") if isinstance(data.get("chunk"), Mapping) else {}
            chunk_type = str(chunk.get("type") or "")
            if chunk_type in {"text-delta", "text"}:
                pending_assistant[turn_id] = pending_assistant.get(turn_id, "") + str(
                    chunk.get("text") or ""
                )
        elif kind == "assistant/message":
            text = _dsh_message_text(data) or pending_assistant.get(turn_id, "")
            pending_assistant.pop(turn_id, None)
            finalized_assistant.add(turn_id)
            if not str(text or "").strip():
                continue
            items.append({
                "kind": "assistant",
                "turn_id": turn_id,
                "text": strip_leak(text, _known_tool),
                "citations": [],
                "stop_reason": "completed",
            })
        elif kind == "tool/call":
            call_id = _dsh_call_id(data)
            if not call_id:
                continue
            _ensure_dsh_tool_card(
                items, cards, call_id=call_id, turn_id=turn_id, seq=seq, data=data,
            )
        elif kind == "tool/result":
            call_id = _dsh_call_id(data)
            if not call_id:
                continue
            card = _ensure_dsh_tool_card(
                items, cards, call_id=call_id, turn_id=turn_id, seq=seq, data=data,
            )
            card["status"] = _dsh_tool_card_status(data)
            card["sequence"] = seq
    for turn_id, text in pending_assistant.items():
        if turn_id in finalized_assistant or not text:
            continue
        items.append({
            "kind": "assistant",
            "turn_id": turn_id,
            "text": strip_leak(text, _known_tool),
            "citations": [],
            "stop_reason": None,
        })
    if items:
        return items
    for turn in session.turns:
        items.append({"kind": "user", "turn_id": turn.turn_id, "text": turn.text})
        if turn.status != "running" or turn.answer:
            items.append({
                "kind": "assistant",
                "turn_id": turn.turn_id,
                "text": turn.answer,
                "citations": list(turn.citations),
                "stop_reason": turn.stop_reason,
            })
    return items


def _dsh_turn_open(history_entries: list[Mapping[str, Any]]) -> bool:
    open_turns = 0
    for raw in history_entries:
        event = _dsh_event_payload(raw)
        kind = str(event.get("type") or "")
        if kind == "turn/start":
            open_turns += 1
        elif kind == "turn/end" and open_turns:
            open_turns -= 1
    return open_turns > 0


def _dsh_event_type(raw: Mapping[str, Any]) -> str:
    return str(_dsh_event_payload(raw).get("type") or "")


def _dsh_event_turn(raw: Mapping[str, Any]) -> Any:
    data = _dsh_event_payload(raw).get("data")
    if isinstance(data, Mapping):
        return data.get("turn")
    return None


def _dsh_history_missing_turn_start(history_entries: list[Mapping[str, Any]]) -> bool:
    """True when a numbered live event references a turn whose start is absent.

    Sidecar-internal events without a turn number (e.g. the session-title LLM
    request logging its own user/message) belong to no turn and must not keep
    the session running forever.
    """

    started: set[Any] = set()
    mentioned: set[Any] = set()
    for raw in history_entries:
        kind = _dsh_event_type(raw)
        turn = _dsh_event_turn(raw)
        if turn is None:
            continue
        if kind == "turn/start":
            started.add(turn)
        elif kind in LIVE_DSH_KINDS:
            mentioned.add(turn)
    return bool(mentioned - started)


def classify_dsh_status(
    entries: list[Mapping[str, Any]],
    *,
    history_complete: bool,
    awaiting_turn_end: bool,
    cancel_pending: bool,
    timed_out: bool = False,
    current_status: str = "idle",
    current_stop: str | None = None,
) -> tuple[str, bool, str | None, bool, bool]:
    """Map sidecar history + local run flags to desktop session status.

    Running is owned by this process after a successful prompt (or an already
    running row) until a matching ``turn/end`` is seen. Incomplete / empty
    history never flips a live turn to idle or completed.
    """

    open_turn = _dsh_turn_open(entries)
    has_end = any(_dsh_event_type(item) == "turn/end" for item in entries)
    has_user = any(_dsh_event_type(item) == "user/message" for item in entries)
    incomplete = (not history_complete) or _dsh_history_missing_turn_start(entries)
    in_flight = awaiting_turn_end or current_status == "running"

    if timed_out:
        return "failed", False, "timeout", False, True
    if cancel_pending:
        status = "idle" if current_status == "running" else current_status
        if status == "running":
            status = "idle"
        return status, False, current_stop, False, open_turn
    if in_flight:
        if has_end and not open_turn and not incomplete:
            return "completed", False, "completed", False, False
        return "running", True, current_stop, True, False
    if current_status in {"completed", "failed"}:
        return current_status, False, current_stop, False, False
    if has_end and not open_turn and has_user:
        return "completed", False, "completed", False, False
    if open_turn or incomplete:
        return "running", True, current_stop, awaiting_turn_end, False
    if has_user:
        return "completed", False, "completed", False, False
    return "idle", False, current_stop, False, False


class SessionHub:
    def __init__(
        self,
        *,
        outputs_dir: Path,
        projects_root: Path,
        scripted_path: Path,
        display: DisplayHub | None = None,
        cache_root: Path | None = None,
        kernel: str | None = None,
        dsh_host: DshHostClient | None = None,
        runtime_dir: Path | None = None,
    ) -> None:
        self.outputs_dir = outputs_dir
        self.projects_root = projects_root
        self.scripted_path = scripted_path
        self.runtime_dir = runtime_dir or projects_root.parent
        self._dsh_host = dsh_host
        del kernel
        self.kernel = KERNEL_DSH
        self.kernel_requested = KERNEL_DSH
        from cdm_ir.vnext.dsh_host import probe_dsh_host

        probe_client = dsh_host or DshHostClient(runtime_dir=self.runtime_dir)
        ok, reason = probe_dsh_host(probe_client)
        self.kernel_fallback_reason = None if ok else reason
        self.display = display or DisplayHub(
            outputs_dir=outputs_dir,
            cache_root=cache_root or (projects_root.parent / "desktop-cache"),
            projects_root=projects_root,
        )
        self._sessions: dict[str, SessionState] = {}
        self._runtimes: dict[str, ProjectRuntime] = {}
        self._lock = threading.Lock()
        # Held from aligning the host's default route through session.create /
        # selectModel, so concurrent creates cannot stamp each other's route.
        self._dsh_model_lock = threading.Lock()
        self._intake_locks: dict[str, threading.Lock] = {}
        self._warmup_keys: set[str] = set()
        self._building_model_import_threads: dict[str, threading.Thread] = {}
        self._building_model_imports: dict[str, dict[str, Any]] = {}
        self._resolve_warmups: dict[str, dict[str, Any]] = {}
        self._plan_reparse_projects: set[str] = set()
        self._runtime_load_locks: dict[str, threading.Lock] = {}
        self._prewarm_thread: threading.Thread | None = None
        # Last head_sequence seen per session; only maintained while the
        # "session" trace switch is on (poll-jump instrumentation, phase 3).
        self._trace_heads: dict[str, int] = {}

    def dsh_host(self) -> DshHostClient:
        if self._dsh_host is None:
            self._dsh_host = DshHostClient(runtime_dir=self.runtime_dir)
        return self._dsh_host

    def _ensure_dsh_ready(self) -> None:
        from cdm_ir.vnext.dsh_host import probe_dsh_host

        ok, reason = probe_dsh_host(self.dsh_host())
        if ok:
            self.kernel_fallback_reason = None
            return
        self.kernel_fallback_reason = reason
        raise BridgeError("internal", f"{DSH_UNAVAILABLE_MESSAGE} ({reason})")

    def runtime(self, project_id: str, *, import_ground: bool = False) -> ProjectRuntime:
        with self._lock:
            current = self._runtimes.get(project_id)
        if current is not None and not import_ground:
            # A stale quality stamp re-imports the whole building model
            # (minutes on real projects). Never run that inline — and never
            # under self._lock, which serialized every other request behind it.
            self._schedule_building_model_import(project_id, current)
            return current
        # ProjectRuntime.open alone costs tens of seconds on real projects
        # (commit-bundle verification). Dedupe concurrent cold loads per
        # project so a request racing the boot prewarm waits instead of
        # re-doing that work; different projects still load in parallel.
        with self._runtime_load_lock(project_id):
            with self._lock:
                current = self._runtimes.get(project_id)
            if current is not None and not import_ground:
                self._schedule_building_model_import(project_id, current)
                return current
            runtime = ensure_runtime(
                projects_root=self.projects_root,
                outputs_dir=self.outputs_dir,
                project_id=project_id,
                import_ground=import_ground,
                defer_building_model_import=True,
            )
            self._maybe_intake(project_id, runtime)
            with self._lock:
                self._runtimes[project_id] = runtime
            self._schedule_plan_reparse(project_id, runtime)
        self._schedule_resolve_warmup(project_id, runtime)
        self._schedule_building_model_import(project_id, runtime)
        return runtime

    def _runtime_load_lock(self, project_id: str) -> threading.Lock:
        with self._lock:
            lock = self._runtime_load_locks.get(project_id)
            if lock is None:
                lock = threading.Lock()
                self._runtime_load_locks[project_id] = lock
            return lock

    def prewarm_projects(self) -> None:
        """Load every outputs project in the background (dev boot hook).

        Cold ProjectRuntime.open plus the deferred building-model import both
        take minutes on real data; warming them right after boot means the
        first POST /sessions usually hits a cached runtime.
        """
        with self._lock:
            if self._prewarm_thread is not None and self._prewarm_thread.is_alive():
                return
            thread = threading.Thread(
                target=self._prewarm_projects_safe,
                daemon=True,
                name="project-prewarm",
            )
            self._prewarm_thread = thread
        thread.start()

    def _prewarm_projects_safe(self) -> None:
        from .catalog import list_projects

        try:
            listed = list_projects(self.outputs_dir)
        except Exception:
            logger.warning("project prewarm: listing failed", exc_info=True)
            return
        project_ids = [
            str(item.get("project_id") or "").strip()
            for item in listed.get("projects") or ()
        ]
        # Projects with an existing desktop runtime are the ones in active
        # use; warm those before paying a first-ever intake for the rest.
        project_ids.sort(
            key=lambda pid: not (self.projects_root / pid / "project.json").is_file()
        )
        for project_id in project_ids:
            if not project_id:
                continue
            started = time.monotonic()
            try:
                runtime = self.runtime(project_id)
            except Exception:
                logger.warning(
                    "project prewarm failed for %s", project_id, exc_info=True,
                )
                continue
            logger.info(
                "project prewarm loaded %s in %dms",
                project_id, int((time.monotonic() - started) * 1000),
            )
            self._prebuild_tool_registry(project_id, runtime)

    def _prebuild_tool_registry(self, project_id: str, runtime: ProjectRuntime) -> None:
        """Build the tools/invoke registry before a tool call needs it: the first call after boot,
        an import swap, an intake or a plan intake is often ``ui.state.get``, whose host timeout is
        5 s. Only a ``ProjectRuntime`` keeps one (``_capability_registry``)."""

        if not isinstance(runtime, ProjectRuntime):
            return
        try:
            runtime.tool_registry(self.display.port())
        except Exception:
            logger.warning("tool registry prebuild failed for %s", project_id, exc_info=True)

    def building_model_import_status(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {key: dict(value) for key, value in self._building_model_imports.items()}

    def _schedule_plan_reparse(self, project_id: str, runtime: ProjectRuntime) -> None:
        """Re-run plan intake, once per process, for plans parsed by an older parser.

        plan.read / plan.locate / review findings parse the document live, while
        plan.sections / plan.search read intake facts; a parser upgrade must not
        leave the two disagreeing until someone re-uploads the plan.
        """

        with self._lock:
            if project_id in self._plan_reparse_projects:
                return
            self._plan_reparse_projects.add(project_id)
        threading.Thread(
            target=self._plan_reparse_safe,
            args=(project_id, runtime),
            daemon=True,
            name=f"plan-reparse-{project_id}",
        ).start()

    def _plan_reparse_safe(self, project_id: str, runtime: ProjectRuntime) -> None:
        from cdm_ir.harness.contracts import StopReason
        from cdm_ir.vnext.inbox import record_plan_intake_status

        try:
            entries = runtime.plan_entries_needing_reparse()
        except Exception:
            logger.warning("plan parse-version probe failed for %s", project_id, exc_info=True)
            return
        for entry_id in entries:
            try:
                if runtime.plan_inbox().get_document(entry_id) is None:
                    continue
                record_plan_intake_status(runtime.layout, entry_id, "running")
                result = runtime.run_plan_intake(inbox_entry_id=entry_id)
                stop_reason = getattr(result, "stop_reason", None)
                if stop_reason is StopReason.COMPLETED:
                    record_plan_intake_status(runtime.layout, entry_id, "completed")
                else:
                    reason = getattr(stop_reason, "value", None) or str(stop_reason)
                    record_plan_intake_status(
                        runtime.layout, entry_id, "failed", error=f"stop_reason={reason}",
                    )
            except Exception as error:
                logger.warning(
                    "plan re-parse failed project=%s entry=%s", project_id, entry_id,
                    exc_info=True,
                )
                try:
                    record_plan_intake_status(
                        runtime.layout, entry_id, "failed",
                        error=f"{type(error).__name__}: {error}",
                    )
                except OSError:
                    pass

    def _schedule_building_model_import(
        self, project_id: str, runtime: ProjectRuntime
    ) -> None:
        try:
            if not runtime.building_model_import_pending():
                return
        except Exception:
            logger.warning(
                "building model staleness probe failed for %s", project_id, exc_info=True,
            )
            return
        with self._lock:
            thread = self._building_model_import_threads.get(project_id)
            if thread is not None and thread.is_alive():
                return
            thread = threading.Thread(
                target=self._building_model_import_safe,
                args=(project_id, runtime),
                daemon=True,
                name=f"building-model-import-{project_id}",
            )
            self._building_model_import_threads[project_id] = thread
            self._building_model_imports[project_id] = {
                "state": "running",
                "started_at": utc_now(),
            }
        logger.info("background building-model import scheduled for %s", project_id)
        if trace_enabled("import"):
            emit_trace("import", "scheduled", project_id=project_id)
        thread.start()

    def _run_building_model_import(
        self, project_id: str, runtime: ProjectRuntime
    ) -> Mapping[str, Any]:
        """Execute one import in a worker process (GIL isolation).

        The import pipeline is minutes of pure-Python CPU; on a bridge
        thread it dragged every concurrent tools/invoke past its budget.
        Inline fallback only when the interpreter cannot be spawned at all.
        """

        import subprocess

        from .import_worker import ImportWorkerError, run_import_worker

        if trace_enabled("import"):
            emit_trace("import", "worker_start", project_id=project_id)
        try:
            return run_import_worker(runtime.layout.root)
        except subprocess.TimeoutExpired as exc:
            # POSIX subprocess.run may re-raise without captured output;
            # exc.stderr is then None (or bytes when captured on kill).
            stderr = exc.stderr
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", "replace")
            return {
                "state_hint": "worker_timeout",
                "status": "error",
                "error": f"import worker timed out after {exc.timeout}s",
                "worker_stderr_tail": (stderr or "")[-4000:],
            }
        except ImportWorkerError as exc:
            return {"status": "error", "error": str(exc)}
        except OSError as exc:
            logger.warning(
                "import worker spawn failed for %s (%s); importing inline",
                project_id, exc,
            )
            return runtime.maybe_import_building_model()

    def _building_model_import_safe(self, project_id: str, runtime: ProjectRuntime) -> None:
        started = time.monotonic()
        report: Mapping[str, Any] | None = None
        try:
            report = self._run_building_model_import(project_id, runtime)
        except Exception as exc:  # defensive; the seam should not raise
            logger.exception("background building-model import crashed for %s", project_id)
            state: dict[str, Any] = {"state": "error", "error": str(exc)}
        else:
            duration_ms = int((time.monotonic() - started) * 1000)
            status = str(report.get("status") or "") if isinstance(report, Mapping) else ""
            if status == "error":
                stderr_tail = str(report.get("worker_stderr_tail") or "")
                logger.error(
                    "background building-model import failed for %s after %sms: %s%s",
                    project_id, duration_ms, report.get("error"),
                    f"; worker stderr tail: {stderr_tail!r}" if stderr_tail else "",
                )
                state = {
                    "state": "error",
                    "error": str(report.get("error") or ""),
                    "duration_ms": duration_ms,
                }
            elif status == "ran":
                logger.info(
                    "background building-model import ran for %s in %sms:"
                    " accepted=%s rejected=%s skipped=%s",
                    project_id, duration_ms, report.get("accepted"),
                    report.get("rejected"), report.get("skipped"),
                )
                state = {
                    "state": "ok",
                    "status": "ran",
                    "accepted": report.get("accepted"),
                    "rejected": report.get("rejected"),
                    "skipped": report.get("skipped"),
                    "duration_ms": duration_ms,
                }
                # The worker process wrote new Ledger/Ground records this
                # process has never seen; swap in a freshly opened runtime so
                # every store cache is consistent with the imported state.
                self._refresh_runtime_after_import(project_id)
            else:
                state = {
                    "state": "ok",
                    "status": status or "skipped",
                    "reason": report.get("reason") if isinstance(report, Mapping) else None,
                    "duration_ms": duration_ms,
                }
        state["finished_at"] = utc_now()
        with self._lock:
            self._building_model_imports[project_id] = state
        if trace_enabled("import"):
            # Worker-process internals (in-worker duration + its stderr log
            # tail) ride on the report only; surface them here so one debug
            # trail covers both sides of the process boundary.
            worker_fields: dict[str, Any] = {}
            if isinstance(report, Mapping):
                if report.get("worker_duration_ms") is not None:
                    worker_fields["worker_duration_ms"] = report.get("worker_duration_ms")
                if report.get("worker_stderr_tail"):
                    worker_fields["worker_stderr_tail"] = report.get("worker_stderr_tail")
            emit_trace(
                "import", "finished", project_id=project_id,
                **{key: value for key, value in state.items() if key != "finished_at"},
                **worker_fields,
            )

    def _refresh_runtime_after_import(self, project_id: str) -> None:
        """Swap in a freshly opened runtime after a worker-process import."""

        refresh_started = time.monotonic()
        try:
            with self._runtime_load_lock(project_id):
                runtime = ensure_runtime(
                    projects_root=self.projects_root,
                    outputs_dir=self.outputs_dir,
                    project_id=project_id,
                    defer_building_model_import=True,
                )
                with self._lock:
                    self._runtimes[project_id] = runtime
        except Exception:
            logger.warning(
                "post-import runtime refresh failed for %s; keeping the"
                " pre-import runtime (answers use the previous import)",
                project_id, exc_info=True,
            )
            return
        if trace_enabled("import"):
            emit_trace(
                "import", "runtime_refreshed", project_id=project_id,
                duration_ms=int((time.monotonic() - refresh_started) * 1000),
            )
        self._schedule_resolve_warmup(project_id, runtime, force=True)
        self._prebuild_tool_registry(project_id, runtime)

    def resolve_warmup_status(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {key: dict(value) for key, value in self._resolve_warmups.items()}

    def _schedule_resolve_warmup(
        self,
        project_id: str,
        runtime: ProjectRuntime,
        *,
        force: bool = False,
    ) -> None:
        from cdm_ir.vnext.selection_resolve import resolve_sources_fingerprint

        fingerprint = resolve_sources_fingerprint(runtime.views, runtime.layout.commits)
        key = f"{project_id}:{fingerprint}"
        with self._lock:
            if not force and key in self._warmup_keys:
                return
            self._warmup_keys.add(key)
            self._resolve_warmups[project_id] = {
                "state": "running",
                "started_at": utc_now(),
            }
        thread = threading.Thread(
            target=self._warmup_resolve_safe,
            args=(project_id, runtime),
            daemon=True,
            name=f"resolve-warmup-{project_id}",
        )
        thread.start()

    def _warmup_resolve_safe(self, project_id: str, runtime: ProjectRuntime) -> None:
        from cdm_ir.vnext.selection_resolve import warmup_resolve_sources

        started = time.monotonic()
        try:
            facts, objects, bindings = warmup_resolve_sources(
                runtime.views, project_ref=runtime.project_ref
            )
        except Exception as exc:
            logger.warning("resolve warmup failed for %s", project_id, exc_info=True)
            state: dict[str, Any] = {"state": "error", "error": str(exc)}
        else:
            state = {
                "state": "ok",
                "facts": facts,
                "objects": objects,
                "bindings": bindings,
            }
        state["duration_ms"] = int((time.monotonic() - started) * 1000)
        state["finished_at"] = utc_now()
        with self._lock:
            self._resolve_warmups[project_id] = state

    def _intake_lock(self, project_id: str) -> threading.Lock:
        with self._lock:
            lock = self._intake_locks.get(project_id)
            if lock is None:
                lock = threading.Lock()
                self._intake_locks[project_id] = lock
            return lock

    def _maybe_intake(self, project_id: str, runtime: ProjectRuntime) -> None:
        lock = self._intake_lock(project_id)
        if not lock.acquire(blocking=False):
            return
        try:
            if runtime.intake_is_stale():
                runtime.run_intake()
        except Exception:
            logger.warning("lazy intake failed for project %s", project_id, exc_info=True)
            return
        finally:
            lock.release()

    def run_intake(self, project_id: str) -> dict[str, Any]:
        token = check_token(project_id, kind="project_id")
        runtime = self.runtime(token)
        lock = self._intake_lock(token)
        with lock:
            result = runtime.run_intake()
            digest = runtime.load_digest() or {}
            summary = {
                "session_id": result.session_id,
                "playbook_id": result.playbook_id,
                "stop_reason": result.stop_reason.value,
                "sheet_count": int(digest.get("sheet_count") or 0),
                "digest_fresh": not runtime.digest_is_stale(),
            }
        self._prebuild_tool_registry(token, runtime)
        return summary

    def get(self, session_id: str) -> SessionState:
        token = check_token(session_id, kind="session")
        found = self._lookup_session(token)
        if found is None:
            raise BridgeError("not_found", f"session not found: {session_id}")
        return found

    def _lookup_session(self, token: str) -> SessionState | None:
        with self._lock:
            session = self._sessions.get(token)
            if session is not None:
                return session
            for item in self._sessions.values():
                if item.dsh_session_id == token:
                    return item
        hydrated = self._hydrate(token)
        if hydrated is not None:
            with self._lock:
                existing = self._sessions.get(hydrated.session_id)
                if existing is not None:
                    return existing
                self._sessions[hydrated.session_id] = hydrated
            return hydrated
        mapped = self._desktop_id_for_dsh(token)
        if mapped and mapped != token:
            return self._lookup_session(mapped)
        return None

    def _desktop_id_for_dsh(self, dsh_id: str) -> str | None:
        if not dsh_id or not self.projects_root.is_dir():
            return None
        for child in self.projects_root.iterdir():
            if not child.is_dir():
                continue
            for row in self._read_index_rows(child.name):
                if str(row.get("dsh_session_id") or "") == dsh_id:
                    session_id = str(row.get("session_id") or "").strip()
                    if session_id:
                        return session_id
        return None

    def create_session(self, body: Mapping[str, Any]) -> dict[str, Any]:
        create_started = time.monotonic()
        project_id = check_token(str(body.get("project_id") or ""), kind="project_id")
        drawing_id = check_token(str(body.get("drawing_id") or ""), kind="drawing_id")
        region_raw = body.get("region_id")
        region_id = check_token(str(region_raw), kind="region_id") if region_raw else None
        root = project_root(self.outputs_dir, project_id)
        workspace = load_workspace(root)
        disciplines = [str(item) for item in (workspace.get("disciplines") or ()) if str(item).strip()]
        sheet = get_sheet(self.outputs_dir, project_id, drawing_id)
        skill_ids = tuple(str(item) for item in (body.get("skill_ids") or _default_skills(disciplines)))
        if not any(item.startswith("constitution.") for item in skill_ids):
            raise BridgeError("bad_request", "skill_ids must include a constitution skill")
        stack = _compose_skills(skill_ids)
        objects = tuple(
            str(item) for item in (body.get("allowed_object_types") or _default_objects(disciplines))
        )
        provider_name = normalize_provider(body.get("provider") or "scripted")
        requested_effort = parse_reasoning_effort(body.get("reasoning_effort"))
        timeout_seconds = parse_timeout_seconds(body.get("timeout_seconds")) or DEFAULT_SESSION_TIMEOUT
        agent_preset = resolve_agent_preset(body.get("agent_preset") or body.get("preset"))
        import_ground = bool(body.get("import_ground")) or env_flag("CDM_DESKTOP_IMPORT_GROUND")
        runtime = self.runtime(project_id, import_ground=import_ground)
        stamp = utc_now()
        with self._lock:
            session_id = allocate_session_id(f"desktop:{project_id}", self._sessions)
            session = SessionState(
                session_id=session_id,
                project_id=project_id,
                drawing_id=drawing_id,
                region_id=region_id or sheet.get("default_region_id"),
                sheet_ref=sheet.get("sheet_ref"),
                disciplines=disciplines,
                skill_ids=stack.skill_ids,
                allowed_object_types=objects,
                provider=provider_name,
                requested_reasoning_effort=requested_effort,
                runtime_root=runtime.layout.root,
                project_ref=runtime.project_ref,
                timeout_seconds=timeout_seconds,
                title=TITLE_NEW,
                first_message=None,
                created_at=stamp,
                updated_at=stamp,
                kernel=KERNEL_DSH,
                agent_preset=agent_preset,
            )
            self._sessions[session_id] = session
        try:
            self._ensure_dsh_ready()
            self._bind_dsh_session(session)
        except Exception:
            with self._lock:
                self._sessions.pop(session_id, None)
            if trace_enabled("session"):
                emit_trace(
                    "session", "create_failed",
                    session_id=session_id, project_id=project_id,
                    duration_ms=round((time.monotonic() - create_started) * 1000.0, 2),
                )
            raise
        self._upsert_index(session)
        if trace_enabled("session"):
            emit_trace(
                "session", "create",
                session_id=session_id, project_id=project_id,
                drawing_id=drawing_id or None, provider=provider_name,
                dsh_session_id=session.dsh_session_id or None,
                duration_ms=round((time.monotonic() - create_started) * 1000.0, 2),
            )
        return {
            "session_id": session_id,
            "project_id": project_id,
            "runtime_root": str(runtime.layout.root),
            "project_ref": runtime.project_ref,
            "provider": provider_name,
            "reasoning_effort": session.reasoning_effort,
            "timeout_seconds": timeout_seconds,
            "skill_ids": list(stack.skill_ids),
            "status": "idle",
            "kernel": session.kernel,
            "agent_preset": session.agent_preset,
            # "running" while a background building-model re-import is in
            # flight; answers use the previous import until it lands.
            "building_model_import": self.building_model_import_status().get(project_id),
        }

    def post_message(self, session_id: str, body: Mapping[str, Any] | str) -> dict[str, Any]:
        session = self.get(session_id)
        if isinstance(body, str):
            payload: dict[str, Any] = {"text": body}
        else:
            payload = dict(body)
        goal = str(payload.get("text") or "").strip()
        if not goal:
            raise BridgeError("bad_request", "text is required")
        if "provider" in payload and payload.get("provider") not in (None, ""):
            session.provider = normalize_provider(payload.get("provider"))
        if "reasoning_effort" in payload:
            session.requested_reasoning_effort = parse_reasoning_effort(payload.get("reasoning_effort"))
        if "timeout_seconds" in payload and payload.get("timeout_seconds") not in (None, ""):
            parsed = parse_timeout_seconds(payload.get("timeout_seconds"))
            if parsed is not None:
                session.timeout_seconds = parsed
        if session.kind != CHAT_KIND:
            raise BridgeError("bad_request", "cannot post chat messages to a playbook session")
        if not session.dsh_session_id:
            raise BridgeError(
                "internal",
                "session has no dsh binding; legacy chat sessions cannot continue — create a new session",
            )
        self._sync_dsh_model(session)
        posted = self._post_dsh_message(session, goal, prompt=self._turn_prompt(session, goal))
        return {**posted, "provider": session.provider, "reasoning_effort": session.reasoning_effort}

    def _turn_prompt(self, session: SessionState, goal: str) -> str:
        """Restate the live selection for the model without touching the turn text.

        The chip is renderer-side state, so a bare 「这个对象」 arrives with
        nothing to resolve. Doing this here rather than in the renderer keeps
        direct API callers (QA gates, scripts) on the same turn shape; the
        renderer keeps its own copy and this one detects it and stands down.
        A dragged box has no renderer-side copy at all, so this is the only
        place it gets stated.
        """

        try:
            snapshot = self.display.port().get_state(session.project_id)
        except BridgeError:
            snapshot = None
        # A missing snapshot used to end the turn here, which also silenced the
        # plan branch -- but a plan question asks about a document, not the
        # canvas, and the API-only callers this restatement exists for are
        # exactly the ones that never post a snapshot.
        if not isinstance(snapshot, Mapping):
            snapshot = None
        active = snapshot.get("active_object") if snapshot else None
        region = snapshot.get("selection_region") if snapshot else None
        drawing = str((snapshot.get("drawing_id") if snapshot else "") or session.drawing_id or "")
        return with_pick_context(
            goal,
            active if isinstance(active, Mapping) else None,
            region=region if isinstance(region, Mapping) else None,
            drawing_id=drawing,
            # Only a snapshot that reports both slots empty proves the canvas
            # is idle; a region selection is a selection, and no snapshot at
            # all proves nothing.
            state_empty=snapshot is not None and active is None and region is None,
            # plan.list walks the ground index; only the plan branch reads the
            # roll, so every other turn skips the probe.
            plan_documents=(
                self._plan_documents(session.project_id) if PLAN_WORD in goal else None
            ),
        )

    def _plan_documents(self, project_id: str) -> list[dict[str, Any]]:
        """The plan library as plan.list reports it, or nothing.

        Same executor the HTTP route and the model's own plan.list run, called
        in-process: composing a turn must not depend on the bridge being able to
        reach itself. Every failure returns empty rather than raising, because a
        library that cannot be read is not a library that is empty, and the turn
        has to go out either way -- ``plan_library_line`` says nothing when it is
        handed nothing.
        """

        from cdm_ir.capabilities.plan_tools import invoke_plan_tool
        from cdm_ir.kernel import RecordScope

        try:
            runtime = self.runtime(project_id)
            if not runtime.layout.ground_index.is_file():
                return []
            envelope = invoke_plan_tool(
                "plan.list",
                {},
                index=runtime.ground_index(),
                scope=RecordScope(project_ref=runtime.project_ref),
            )
        except Exception:
            logger.debug("plan library unreadable for %s", project_id, exc_info=True)
            return []
        if not isinstance(envelope, Mapping) or envelope.get("status") not in ("ok", "truncated"):
            return []
        data = envelope.get("data")
        documents = data.get("documents") if isinstance(data, Mapping) else None
        return [item for item in (documents or ()) if isinstance(item, Mapping)]

    def _bind_dsh_session(self, session: SessionState) -> None:
        host = self.dsh_host()
        cwd = str(session.runtime_root)
        # scripted is a Python test/QA stub; DSH has no scripted adapter.
        scripted = session.provider == "scripted"
        with self._dsh_model_lock:
            if not scripted:
                self._align_dsh_default(host, session)
            try:
                value = host.session_create(
                    session_id=session.session_id,
                    cwd=cwd,
                    agent_preset=session.agent_preset,
                )
                dsh_id = str(value.get("sessionId") or session.session_id)
            except DshHostError as error:
                if error.code != "session-conflict":
                    raise BridgeError("internal", f"Cadh session.create 失败: {error.message}") from error
                try:
                    value = host.session_create(cwd=cwd, agent_preset=session.agent_preset)
                except DshHostError as retry_error:
                    raise BridgeError(
                        "internal", f"Cadh session.create 失败: {retry_error.message}",
                    ) from retry_error
                dsh_id = str(value.get("sessionId") or "")
                if not dsh_id:
                    raise BridgeError("internal", "Cadh session.create 未返回 sessionId")
            session.dsh_session_id = dsh_id
            if trace_enabled("session"):
                emit_trace(
                    "session", "bind",
                    session_id=session.session_id, dsh_session_id=dsh_id,
                    provider=session.provider,
                )
            if scripted:
                return
            try:
                self._select_dsh_model(host, session)
            except DshHostError as error:
                self._discard_dsh_session(host, dsh_id)
                session.dsh_session_id = None
                raise BridgeError("internal", f"dsh selectModel failed: {error.message}") from error

    def _dsh_host_identity(self) -> str | None:
        """The host process selections were applied in; a restarted host forgets them."""

        host = self.dsh_host()
        record = load_dsh_host_record(host.runtime_dir or self.runtime_dir)
        if record is None or (record.get("pid") is None and record.get("startedAt") is None):
            return None
        return f"{record.get('pid')}@{record.get('startedAt')}"

    def _align_dsh_default(self, host: DshHostClient, session: SessionState) -> None:
        """Point the host's global default at this session's route before dsh stamps it.

        dsh copies the global default into agent.options when it creates or
        resumes an agent, and sub-agents / workflow children inherit
        agent.options -- not the route a later selectModel picks. The host has no
        session-free way to set that default: selectModel on a blank carrier
        session saves it, then the carrier is discarded.
        """

        provider, model = dsh_model_selection(session.provider)
        requested_effort = session.requested_reasoning_effort
        try:
            described = host.host_describe()
        except DshHostError:
            described = {}
        if (
            described.get("provider") == provider
            and described.get("model") == model
            and (requested_effort is None or described.get("reasoningEffort") == requested_effort)
        ):
            return
        carrier_id = ""
        try:
            created = host.session_create(cwd=str(session.runtime_root), agent_preset=session.agent_preset)
            carrier_id = str(created.get("sessionId") or "")
            if carrier_id:
                try:
                    host.session_select_model(
                        carrier_id,
                        provider,
                        model,
                        reasoning_effort=requested_effort,
                    )
                except DshHostError:
                    if requested_effort is not None:
                        host.session_select_model(carrier_id, provider, model)
                    else:
                        raise
        except DshHostError as error:
            # The session's own selectModel below reports an unusable route.
            logger.warning("dsh default route not moved to %s/%s: %s", provider, model, error.message)
        finally:
            self._discard_dsh_session(host, carrier_id)
        if trace_enabled("session"):
            emit_trace(
                "session", "default_align",
                session_id=session.session_id, provider=provider, model=model,
                previous_provider=described.get("provider"), previous_model=described.get("model"),
            )

    def _select_dsh_model(self, host: DshHostClient, session: SessionState) -> None:
        provider, model = dsh_model_selection(session.provider)
        requested_effort = session.requested_reasoning_effort
        sid = session.dsh_session_id or session.session_id
        try:
            value = host.session_select_model(sid, provider, model, reasoning_effort=requested_effort)
        except DshHostError:
            # Fallback gracefully if a non-reasoning model (e.g. Qwen/Bailian) rejects reasoningEffort.
            if requested_effort is not None:
                value = host.session_select_model(sid, provider, model)
            else:
                raise
        selected = value.get("selected")
        effort = selected.get("reasoningEffort") if isinstance(selected, Mapping) else None
        session.reasoning_effort = str(effort) if effort else None
        session.dsh_model = (provider, model)
        session.dsh_reasoning_effort = requested_effort
        session.dsh_host_identity = self._dsh_host_identity()

    def _sync_dsh_model(self, session: SessionState) -> None:
        """Re-apply the session's route when the host may be serving another one.

        A host that resumes a session from its log runs the route recorded
        there (sessions from before the native route: the pi-ai route) until
        selectModel, a restarted host forgot every selection, and a provider
        sent with the message has to reach the host as well.
        """

        if session.provider == "scripted" or not session.dsh_session_id:
            return
        identity = self._dsh_host_identity()
        same_host = identity is not None and session.dsh_host_identity == identity
        if (
            same_host
            and session.dsh_model == dsh_model_selection(session.provider)
            and session.dsh_reasoning_effort == session.requested_reasoning_effort
        ):
            return
        host = self.dsh_host()
        with self._dsh_model_lock:
            if not same_host or session.dsh_reasoning_effort != session.requested_reasoning_effort:
                self._align_dsh_default(host, session)
            try:
                self._select_dsh_model(host, session)
            except DshHostError as error:
                raise BridgeError("internal", f"dsh selectModel failed: {error.message}") from error

    def _discard_dsh_session(self, host: DshHostClient, dsh_id: str) -> None:
        """Best-effort sidecar cleanup. Host RPC has no session.delete."""

        if not dsh_id:
            return
        try:
            host.session_cancel(dsh_id)
        except DshHostError:
            pass
        try:
            host.workspace_archive_session(dsh_id)
        except DshHostError:
            pass

    def _disarm_timeout(self, session: SessionState) -> None:
        timer = session.timeout_timer
        session.timeout_timer = None
        if timer is not None:
            timer.cancel()

    def _arm_timeout(self, session: SessionState) -> None:
        self._disarm_timeout(session)
        delay = max(1, int(session.timeout_seconds))
        timer = threading.Timer(delay, self._on_session_timeout, args=(session.session_id,))
        timer.daemon = True
        session.timeout_timer = timer
        timer.start()

    def _session_past_deadline(self, session: SessionState) -> bool:
        started = session.prompt_started_at
        if started is None:
            return False
        return time.monotonic() >= started + float(session.timeout_seconds)

    def _on_session_timeout(self, session_id: str) -> None:
        try:
            session = self._lookup_session(session_id)
            if session is None or not session.awaiting_turn_end:
                return
            if not self._session_past_deadline(session):
                return
            self._timeout_session(session)
        except Exception:
            return

    def _timeout_session(self, session: SessionState) -> None:
        dsh_id = session.dsh_session_id or session.session_id
        try:
            self.dsh_host().session_cancel(dsh_id)
        except DshHostError:
            pass
        with session.lock:
            session.awaiting_turn_end = False
            session.cancel_pending = True
            session.nudge_after_seq = None
            session.busy = False
            session.status = "failed"
            session.stop_reason = "timeout"
            session.updated_at = utc_now()
            if session.turns:
                last = session.turns[-1]
                if last.status == "running":
                    last.status = "failed"
                    last.stop_reason = "timeout"
            self._disarm_timeout(session)
        self._upsert_index(session)

    def _fetch_dsh_history(self, dsh_id: str) -> tuple[list[Mapping[str, Any]], bool]:
        host = self.dsh_host()
        by_seq: dict[int, Mapping[str, Any]] = {}
        extras: list[Mapping[str, Any]] = []
        before_seq: int | None = None
        has_more = False
        for _ in range(HISTORY_MAX_PAGES):
            page = host.session_history(
                dsh_id,
                before_seq=before_seq,
                max_messages=HISTORY_PAGE_SIZE,
            )
            raw_events = [
                item for item in (page.get("events") or ())
                if isinstance(item, Mapping)
            ]
            has_more = bool(page.get("hasMore"))
            page_seqs: list[int] = []
            for item in raw_events:
                event = _dsh_event_payload(item)
                seq = event.get("seq")
                if isinstance(seq, int):
                    by_seq[seq] = item
                    page_seqs.append(seq)
                else:
                    extras.append(item)
            if not has_more:
                break
            entries = [by_seq[key] for key in sorted(by_seq)]
            if any(_dsh_event_type(item) == "turn/start" for item in entries):
                if not _dsh_history_missing_turn_start(entries):
                    has_more = False
                    break
            if not page_seqs:
                break
            oldest = min(page_seqs)
            if before_seq is not None and oldest >= before_seq:
                break
            before_seq = oldest
        entries = [by_seq[key] for key in sorted(by_seq)]
        if extras:
            entries.extend(extras)
        return entries, has_more

    def _post_dsh_message(
        self, session: SessionState, goal: str, *, prompt: str | None = None,
    ) -> dict[str, Any]:
        with session.lock:
            turn_id = f"turn-{session.turn_base + len(session.turns) + 1}"
            turn = TurnRecord(turn_id=turn_id, text=goal)
            session.turns.append(turn)
            session.busy = True
            session.status = "running"
            session.stop_reason = None
            session.cancel_pending = False
            session.awaiting_turn_end = True
            session.nudge_after_seq = None
            session.prompt_started_at = time.monotonic()
            session.updated_at = utc_now()
            if session.first_message is None:
                snippet = clip_title(goal)
                session.first_message = snippet
                session.title = snippet
        self._upsert_index(session)
        dsh_id = session.dsh_session_id or session.session_id
        try:
            # session.prompt wire is sessionId/mode/content only — no timeout field.
            self.dsh_host().session_prompt(dsh_id, prompt or goal, mode="queue")
        except DshHostError as error:
            with session.lock:
                turn.status = "failed"
                turn.answer = error.message
                session.busy = False
                session.status = "failed"
                session.stop_reason = "tool_failed"
                session.awaiting_turn_end = False
                session.updated_at = utc_now()
                self._disarm_timeout(session)
            self._upsert_index(session)
            raise BridgeError("internal", f"Cadh session.prompt 失败: {error.message}") from error
        self._arm_timeout(session)
        return {"session_id": session.session_id, "turn_id": turn_id, "status": "running"}

    def _dsh_events(self, session: SessionState, after_sequence: int) -> dict[str, Any]:
        dsh_id = session.dsh_session_id or session.session_id
        try:
            entries, has_more = self._fetch_dsh_history(dsh_id)
        except DshHostError as error:
            raise BridgeError("internal", f"Cadh session.history 失败: {error.message}") from error
        chat_items = project_dsh_chat_items(session, entries)
        dsh_events = project_dsh_session_events(entries, after_sequence=after_sequence)
        head = 0
        for item in entries:
            event = _dsh_event_payload(item)
            seq = event.get("seq")
            if isinstance(seq, int) and seq > head:
                head = seq
        open_turn = _dsh_turn_open(entries)
        has_end = any(_dsh_event_type(item) == "turn/end" for item in entries)
        nudged = session.nudge_after_seq
        nudge_pending = nudged is not None and not any(
            _dsh_event_type(item) == "turn/end" and (_dsh_event_payload(item).get("seq") or 0) > nudged for item in entries
        )
        timed_out = False
        if session.awaiting_turn_end and (nudge_pending or not (has_end and not open_turn)):
            if self._session_past_deadline(session):
                self._timeout_session(session)
                timed_out = True
        prompt = ""
        with session.lock:
            previous = (session.status, session.busy, session.stop_reason)
            waiting = session.awaiting_turn_end
            status, busy, stop, awaiting, cancel_pending = classify_dsh_status(
                entries,
                history_complete=not has_more,
                awaiting_turn_end=session.awaiting_turn_end,
                cancel_pending=session.cancel_pending,
                timed_out=timed_out or session.stop_reason == "timeout",
                current_status=session.status,
                current_stop=session.stop_reason,
            )
            if status == "completed" and waiting and nudge_pending:
                status, busy, stop, awaiting = "running", True, None, True
            elif status == "completed" and waiting and session.turns and session.leak_nudged != session.turns[-1].turn_id:
                leaked = leaked_answer(entries)
                if leaked is not None:
                    prompt = nudge(called_name(leaked, _known_tool))
                    session.leak_nudged = session.turns[-1].turn_id
                    session.nudge_after_seq = head
                    session.turn_base += 1  # the nudge is a turn of its own in dsh
                    status, busy, stop, awaiting = "running", True, None, True
            if status != "running":
                session.nudge_after_seq = None
            session.status = status
            session.busy = busy
            session.stop_reason = stop
            session.awaiting_turn_end = awaiting
            session.cancel_pending = cancel_pending
            if status in {"completed", "failed", "idle"} and session.turns:
                last = session.turns[-1]
                if last.status == "running":
                    last.status = status
                    last.stop_reason = stop
            if status != "running":
                self._disarm_timeout(session)
            session.updated_at = utc_now()
            changed = previous != (session.status, session.busy, session.stop_reason)
        if prompt:
            self._send_nudge(session, prompt)
            changed = True
        if changed:
            self._upsert_index(session)
        if trace_enabled("session"):
            previous_head = self._trace_heads.get(session.session_id)
            if previous_head is None or head != previous_head:
                self._trace_heads[session.session_id] = head
                emit_trace(
                    "session", "poll_head",
                    session_id=session.session_id, head=head,
                    previous=previous_head, status=session.status,
                    regressed=bool(previous_head is not None and head < previous_head),
                )
                if previous_head is not None and head < previous_head:
                    logger.warning(
                        "dsh head_sequence regressed for %s: %s -> %s",
                        session.session_id, previous_head, head,
                    )
        return {
            "session_id": session.session_id,
            "status": session.status,
            "stop_reason": session.stop_reason,
            "head_sequence": head,
            "events": [],
            "chat_items": chat_items,
            "dsh_events": dsh_events,
        }

    def _send_nudge(self, session: SessionState, prompt: str) -> None:
        """Ask the model once to make the tool call its answer wrote as text; the turn
        completes as it was when the prompt cannot be sent."""

        dsh_id = session.dsh_session_id or session.session_id
        try:
            self.dsh_host().session_prompt(dsh_id, prompt, mode="queue")
        except DshHostError as error:
            logger.warning("leaked tool call nudge failed for %s: %s", session.session_id, error.message)
            with session.lock:
                session.nudge_after_seq = None
                session.turn_base -= 1
                session.status, session.busy, session.stop_reason = "completed", False, "completed"
                session.awaiting_turn_end = False
                if session.turns and session.turns[-1].status == "running":
                    session.turns[-1].status, session.turns[-1].stop_reason = "completed", "completed"
                self._disarm_timeout(session)
            return
        if trace_enabled("session"):
            emit_trace("session", "leak_nudge", session_id=session.session_id, dsh_session_id=dsh_id)

    def cancel_session(self, session_id: str) -> dict[str, Any]:
        session = self.get(session_id)
        if session.kind != CHAT_KIND:
            return {
                "ok": False,
                "error": {
                    "code": "not_supported",
                    "message": "session.cancel is only for dsh chat sessions",
                },
            }
        dsh_id = session.dsh_session_id or session.session_id
        try:
            self.dsh_host().session_cancel(dsh_id)
        except DshHostError as error:
            raise BridgeError("internal", f"Cadh session.cancel 失败: {error.message}") from error
        with session.lock:
            session.busy = False
            session.awaiting_turn_end = False
            session.cancel_pending = True
            session.nudge_after_seq = None
            if session.status == "running":
                session.status = "idle"
            session.updated_at = utc_now()
            self._disarm_timeout(session)
        self._upsert_index(session)
        if trace_enabled("session"):
            emit_trace(
                "session", "cancel",
                session_id=session.session_id,
                dsh_session_id=dsh_id,
                status=session.status,
            )
        return {"session_id": session.session_id, "accepted": True}

    def run_playbook(self, body: Mapping[str, Any]) -> dict[str, Any]:
        project_id = check_token(str(body.get("project_id") or ""), kind="project_id")
        playbook_id = str(body.get("playbook_id") or "").strip()
        try:
            playbook = get_playbook(playbook_id)
        except KeyError as error:
            raise BridgeError("unknown_playbook", str(error)) from error
        drawing_id = str(body.get("drawing_id") or "").strip()
        if drawing_id:
            check_token(drawing_id, kind="drawing_id")
        import_ground = bool(body.get("import_ground")) or env_flag("CDM_DESKTOP_IMPORT_GROUND")
        search_text = str(body.get("search_text") or playbook.default_search_text)
        root = project_root(self.outputs_dir, project_id)
        workspace = load_workspace(root)
        disciplines = [str(item) for item in (workspace.get("disciplines") or ()) if str(item).strip()]
        sheet_ref = None
        if drawing_id:
            sheet_ref = get_sheet(self.outputs_dir, project_id, drawing_id).get("sheet_ref")
        runtime = self.runtime(project_id, import_ground=import_ground)
        with self._lock:
            session_id = allocate_session_id(
                f"deterministic:{playbook.playbook_id}", self._sessions
            )
            session = SessionState(
                session_id=session_id,
                project_id=project_id,
                drawing_id=drawing_id,
                region_id=None,
                sheet_ref=sheet_ref,
                disciplines=disciplines,
                skill_ids=playbook.default_skill_ids,
                allowed_object_types=playbook.allowed_object_types,
                provider="deterministic",
                runtime_root=runtime.layout.root,
                project_ref=runtime.project_ref,
                kind="playbook",
                playbook_id=playbook.playbook_id,
                status="running",
                busy=True,
                created_at=utc_now(),
                updated_at=utc_now(),
            )
            session.turns.append(TurnRecord(
                turn_id="turn-1",
                text=f"Run deterministic playbook {playbook.playbook_id}",
            ))
            self._sessions[session_id] = session
        thread = threading.Thread(
            target=self._run_playbook_turn,
            args=(session, playbook.playbook_id, search_text),
            name=f"desktop-playbook-{session_id}",
            daemon=True,
        )
        thread.start()
        return {
            "session_id": session_id,
            "playbook_id": playbook.playbook_id,
            "status": "running",
        }

    def events(self, session_id: str, after_sequence: int) -> dict[str, Any]:
        session = self.get(session_id)
        if session.kind == CHAT_KIND:
            if not session.dsh_session_id:
                raise BridgeError(
                    "internal",
                    "session has no dsh binding; create a new chat session",
                )
            return self._dsh_events(session, after_sequence)
        runtime = self.runtime(session.project_id)
        store = SessionEventStore(runtime.layout.events)
        all_events = [item for item in store.iter_events(session.session_id)]
        filtered = [item for item in all_events if item.sequence > after_sequence]
        head = all_events[-1].sequence if all_events else 0
        result: dict[str, Any] = {
            "session_id": session.session_id,
            "status": session.status,
            "stop_reason": session.stop_reason,
            "head_sequence": head,
            "events": [item.to_dict() for item in filtered],
            "chat_items": project_chat_items(session, all_events),
            "dsh_events": [],
        }
        if session.kind == "playbook" and session.playbook_result:
            result.update(session.playbook_result)
        return result

    def list_sessions(
        self,
        *,
        project_id: str | None = None,
        kind: str = CHAT_KIND,
    ) -> dict[str, Any]:
        wanted = str(kind or CHAT_KIND).strip() or CHAT_KIND
        if wanted != CHAT_KIND:
            raise BridgeError("bad_request", "kind must be chat")
        project_token = check_token(project_id, kind="project_id") if project_id else None
        by_id: dict[str, dict[str, Any]] = {}
        for directory in self._project_dirs(project_token):
            index_rows = [
                row
                for row in self._read_index_rows(directory.name)
                if str(row.get("kind") or CHAT_KIND) == CHAT_KIND
            ]
            source = index_rows or self._summaries_from_events(
                directory / "sessions" / "events.jsonl",
                directory.name,
            )
            for row in source:
                sid = str(row.get("session_id") or "")
                if not sid.startswith("desktop:"):
                    continue
                check_token(sid, kind="session")
                by_id[sid] = _public_summary(row)
        with self._lock:
            memory = list(self._sessions.values())
        for session in memory:
            if session.kind != CHAT_KIND or not session.session_id.startswith("desktop:"):
                continue
            if project_token and session.project_id != project_token:
                continue
            by_id[session.session_id] = self._summary(session)
        sessions = [item for item in by_id.values() if not project_token or item.get("project_id") == project_token]
        sessions.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
        return {"sessions": sessions}

    def _index_path(self, project_id: str) -> Path:
        return self.projects_root / project_id / "sessions" / DESKTOP_INDEX

    def _summary(self, session: SessionState) -> dict[str, Any]:
        return _public_summary({
            "session_id": session.session_id,
            "project_id": session.project_id,
            "drawing_id": session.drawing_id,
            "region_id": session.region_id,
            "title": session.title,
            "first_message": session.first_message,
            "created_at": session.created_at,
            "updated_at": session.updated_at,
            "provider": session.provider,
            "kind": CHAT_KIND if session.kind == CHAT_KIND else session.kind,
            "status": session.status,
            "turn_count": session.turn_base + len(session.turns),
        })

    def _index_record(self, session: SessionState) -> dict[str, Any]:
        row = self._summary(session)
        row["skill_ids"] = list(session.skill_ids)
        row["timeout_seconds"] = session.timeout_seconds
        row["allowed_object_types"] = list(session.allowed_object_types)
        row["sheet_ref"] = session.sheet_ref
        row["disciplines"] = list(session.disciplines)
        row["kernel"] = session.kernel
        row["dsh_session_id"] = session.dsh_session_id
        row["agent_preset"] = session.agent_preset
        return row

    def _read_index_rows(self, project_id: str) -> list[dict[str, Any]]:
        path = self._index_path(project_id)
        if not path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, Mapping) and payload.get("session_id"):
                rows.append(dict(payload))
        return rows

    def _upsert_index(self, session: SessionState) -> None:
        if session.kind != CHAT_KIND or not session.session_id.startswith("desktop:"):
            return
        record = self._index_record(session)
        with self._lock:
            rows = self._read_index_rows(session.project_id)
            replaced = False
            for index, row in enumerate(rows):
                if row.get("session_id") == session.session_id:
                    rows[index] = record
                    replaced = True
                    break
            if not replaced:
                rows.append(record)
            path = self._index_path(session.project_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                encoding="utf-8",
            )

    def _project_dirs(self, project_id: str | None) -> list[Path]:
        root = self.projects_root
        if not root.is_dir():
            return []
        if project_id:
            path = root / project_id
            return [path] if path.is_dir() else []
        return [child for child in sorted(root.iterdir()) if child.is_dir()]

    def _summaries_from_events(self, events_path: Path, project_id: str) -> list[dict[str, Any]]:
        if not events_path.is_file():
            return []
        grouped: dict[str, list[dict[str, Any]]] = {}
        with events_path.open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(row, Mapping):
                    continue
                sid = str(row.get("session_id") or "")
                if not sid.startswith("desktop:"):
                    continue
                grouped.setdefault(sid, []).append(dict(row))
        return [
            summary
            for sid, rows in grouped.items()
            if (summary := self._summary_from_event_rows(sid, rows, project_id)) is not None
        ]

    def _summary_from_event_rows(
        self,
        session_id: str,
        rows: list[dict[str, Any]],
        project_id: str,
    ) -> dict[str, Any] | None:
        if not rows:
            return None
        check_token(session_id, kind="session")
        headers = [row for row in rows if str(row.get("event_type") or "") == "request_header"]
        answers = [row for row in rows if str(row.get("event_type") or "") == "answer"]
        first = headers[0] if headers else rows[0]
        header = {}
        payload = first.get("payload") if isinstance(first.get("payload"), Mapping) else {}
        if isinstance(payload.get("request_header"), Mapping):
            header = dict(payload["request_header"])
        scope = header.get("scope") if isinstance(header.get("scope"), Mapping) else {}
        drawing_id = _ref_tail(scope.get("drawing_ref"), "drawing:")
        goal = str(header.get("goal") or "").strip()
        title = clip_title(goal) if goal else TITLE_NEW
        created = str(rows[0].get("timestamp") or "")
        updated = str(rows[-1].get("timestamp") or created)
        status = "completed" if answers else "idle"
        stop = ""
        if answers:
            answer_payload = answers[-1].get("payload") if isinstance(answers[-1].get("payload"), Mapping) else {}
            stop = str(answer_payload.get("stop_reason") or "")
            if stop and stop not in {"completed", "evidence_insufficient"}:
                if "fail" in stop or stop in {"tool_failed", "model_failed", "provider_failed"}:
                    status = "failed"
        region_id = self._default_region(project_id, drawing_id)
        return _public_summary({
            "session_id": session_id,
            "project_id": project_id,
            "drawing_id": drawing_id,
            "region_id": region_id,
            "title": title,
            "first_message": title if goal else None,
            "created_at": created,
            "updated_at": updated,
            "provider": "scripted",
            "kind": CHAT_KIND,
            "status": status,
            "turn_count": len(headers),
        })

    def _default_region(self, project_id: str, drawing_id: str) -> str | None:
        if not drawing_id:
            return None
        try:
            return get_sheet(self.outputs_dir, project_id, drawing_id).get("default_region_id")
        except BridgeError:
            return None

    def _hydrate(self, session_id: str) -> SessionState | None:
        if not session_id.startswith("desktop:"):
            return None
        rest = session_id[len("desktop:"):]
        project_id, separator, _stamp = rest.rpartition(":")
        if not separator or not project_id:
            return None
        check_token(project_id, kind="project_id")
        index_row = next(
            (row for row in self._read_index_rows(project_id) if row.get("session_id") == session_id),
            None,
        )
        events: list[SessionEvent] = []
        events_path = self.projects_root / project_id / "sessions" / "events.jsonl"
        if events_path.is_file():
            events = [item for item in SessionEventStore(events_path).iter_events(session_id)]
        if index_row is None and not events:
            return None
        header_payload: dict[str, Any] = {}
        for event in events:
            if _event_type(event) == "request_header" and isinstance(event.payload, Mapping):
                raw = event.payload.get("request_header")
                if isinstance(raw, Mapping):
                    header_payload = dict(raw)
                    break
        scope = header_payload.get("scope") if isinstance(header_payload.get("scope"), Mapping) else {}
        drawing_id = str((index_row or {}).get("drawing_id") or _ref_tail(scope.get("drawing_ref"), "drawing:") or "")
        region_id = (index_row or {}).get("region_id")
        if region_id in (None, ""):
            region_id = self._default_region(project_id, drawing_id)
        provider = "scripted"
        if index_row and index_row.get("provider"):
            try:
                provider = normalize_provider(index_row.get("provider"))
            except BridgeError:
                provider = "scripted"
        skill_ids = tuple(str(item) for item in ((index_row or {}).get("skill_ids") or header_payload.get("skill_ids") or ()))
        if not skill_ids:
            skill_ids = _default_skills([])
        objects = tuple(
            str(item) for item in (
                (index_row or {}).get("allowed_object_types")
                or header_payload.get("allowed_object_types")
                or ()
            )
        )
        disciplines = [str(item) for item in ((index_row or {}).get("disciplines") or ())]
        if not disciplines and scope.get("discipline"):
            disciplines = [str(scope.get("discipline"))]
        sheet_ref = (index_row or {}).get("sheet_ref") or scope.get("sheet_ref")
        timeout_seconds = DEFAULT_SESSION_TIMEOUT
        if index_row and index_row.get("timeout_seconds") not in (None, ""):
            try:
                parsed = parse_timeout_seconds(index_row.get("timeout_seconds"))
                if parsed is not None:
                    timeout_seconds = parsed
            except BridgeError:
                timeout_seconds = DEFAULT_SESSION_TIMEOUT
        runtime = self.runtime(project_id)
        created = str((index_row or {}).get("created_at") or (events[0].timestamp if events else utc_now()))
        updated = str((index_row or {}).get("updated_at") or (events[-1].timestamp if events else created))
        title = str((index_row or {}).get("title") or TITLE_NEW)
        first_message = (index_row or {}).get("first_message")
        goal = str(header_payload.get("goal") or "")
        if goal and (first_message is None or CONTEXT_OPENING_RE.match(title.strip())):
            title = clip_title(goal)
            first_message = title
        else:
            title = readable_title(title)
            first_message = readable_title(first_message)
        stored_kernel = str((index_row or {}).get("kernel") or KERNEL_DSH).strip().casefold()
        kernel = KERNEL_DSH if stored_kernel == KERNEL_DSH else stored_kernel or KERNEL_DSH
        dsh_session_id = (index_row or {}).get("dsh_session_id")
        try:
            agent_preset = resolve_agent_preset((index_row or {}).get("agent_preset"))
        except BridgeError:
            agent_preset = AGENT_PRESET_DRAWING
        session = SessionState(
            session_id=session_id,
            project_id=project_id,
            drawing_id=drawing_id,
            region_id=str(region_id) if region_id else None,
            sheet_ref=str(sheet_ref) if sheet_ref else None,
            disciplines=disciplines,
            skill_ids=skill_ids,
            allowed_object_types=objects,
            provider=provider,
            runtime_root=runtime.layout.root,
            project_ref=runtime.project_ref,
            status=str((index_row or {}).get("status") or "idle"),
            timeout_seconds=timeout_seconds,
            title=title,
            first_message=str(first_message) if first_message is not None else None,
            created_at=created,
            updated_at=updated,
            kernel=kernel,
            dsh_session_id=str(dsh_session_id) if dsh_session_id else None,
            agent_preset=agent_preset,
        )
        session.turns = self._turns_from_events(events)
        saved_count = (index_row or {}).get("turn_count")
        if isinstance(saved_count, int) and saved_count > len(session.turns):
            session.turn_base = saved_count - len(session.turns)
        if session.turns:
            last = session.turns[-1]
            session.status = last.status if last.status != "running" else session.status
            session.stop_reason = last.stop_reason
            if session.first_message is None:
                session.first_message = clip_title(last.text)
                session.title = session.first_message
        elif index_row:
            session.status = str(index_row.get("status") or "idle")
        if session.status == "running":
            session.awaiting_turn_end = True
            session.busy = True
            session.prompt_started_at = time.monotonic()
        return session

    @staticmethod
    def _turns_from_events(events: list[SessionEvent]) -> list[TurnRecord]:
        answers: dict[str, SessionEvent] = {}
        turns: list[TurnRecord] = []
        for event in events:
            if _event_type(event) == "answer":
                answers[event.turn_id] = event
        seen: set[str] = set()
        for event in events:
            if _event_type(event) != "request_header":
                continue
            if event.turn_id in seen:
                continue
            seen.add(event.turn_id)
            payload = event.payload if isinstance(event.payload, Mapping) else {}
            header = payload.get("request_header") if isinstance(payload.get("request_header"), Mapping) else {}
            goal = str(header.get("goal") or "")
            answer_event = answers.get(event.turn_id)
            turn = TurnRecord(turn_id=event.turn_id, text=goal, status="idle")
            if answer_event is not None:
                answer_payload = answer_event.payload if isinstance(answer_event.payload, Mapping) else {}
                turn.answer = str(answer_payload.get("answer") or "")
                turn.citations = [str(item) for item in (answer_payload.get("citations") or ())]
                turn.stop_reason = str(answer_payload.get("stop_reason") or "") or None
                kind = str(answer_payload.get("answer_kind") or "").strip()
                turn.answer_kind = kind or None
                turn.status = "completed"
            turns.append(turn)
        return turns

    def _run_playbook_turn(self, session: SessionState, playbook_id: str, search_text: str) -> None:
        turn = session.turns[-1]
        try:
            runtime = self.runtime(session.project_id)
            header = RequestHeader(
                request_id=f"request:{session.session_id}",
                session_id=session.session_id,
                goal=turn.text,
                scope=RecordScope(
                    project_ref=session.project_ref,
                    drawing_ref=f"drawing:{session.drawing_id}" if session.drawing_id else None,
                    sheet_ref=session.sheet_ref,
                    discipline=session.disciplines[0] if session.disciplines else None,
                ),
                skill_ids=session.skill_ids,
                allowed_object_types=session.allowed_object_types,
                caller_ref="deterministic_runner",
            )
            result = runtime.run_playbook(header, playbook_id, search_text=search_text)
            turn.answer = str(result.answer or "")
            turn.citations = [str(item) for item in (result.citations or ())]
            turn.stop_reason = result.stop_reason.value
            turn.status = "completed"
            session.status = "completed"
            session.stop_reason = turn.stop_reason
            session.playbook_result = {
                "session_id": result.session_id,
                "playbook_id": result.playbook_id,
                "stop_reason": result.stop_reason.value,
                "committed_refs": list(result.committed_refs),
                "draft": result.draft,
                "card": result.card,
            }
        except Exception as error:
            turn.answer = str(error)
            turn.stop_reason = "tool_failed"
            turn.status = "failed"
            session.status = "failed"
            session.stop_reason = "tool_failed"
        finally:
            with session.lock:
                session.busy = False
