"""Assist switches (§3.14). Tool arguments never reach these; the agent can only choose to call.

Layers, strongest first: hard off ``CDM_IR_REAL_LLM_DISABLED`` (blocks real
providers, not replay or scripted ones), global ``CDM_IR_ASSIST`` (default
off), the project ``assist`` block of ``settings/project.json``, and the
task's ``enabled_by_default`` from the registry.

Assist is per-project opt-in: ``CDM_IR_ASSIST=1`` alone enables nothing. A
project runs assist tasks only when its block says ``"enabled": true``; a
missing settings file, a missing block, ``{}`` or ``"enabled": null`` mean
``project_disabled``. Images additionally need ``"vision": true``.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from .budget import SESSION_MAX_SECONDS, SESSION_MAX_TOOL_CALLS, SessionQuota, level_budget
from .contract import OutcomeReason


REAL_LLM_DISABLED_ENV = "CDM_IR_REAL_LLM_DISABLED"
ASSIST_ENV = "CDM_IR_ASSIST"
MAX_CONCURRENCY_ENV = "CDM_IR_ASSIST_MAX_CONCURRENCY"
TRACE_ENV = "CDM_IR_ASSIST_TRACE"
RECORD_ENV = "CDM_IR_ASSIST_RECORD"
DEFAULT_MAX_CONCURRENCY = 4
DEFAULT_TEXT_MODEL = "deepseek-flash"
DEFAULT_VISION_MODEL = "deepseek-flash"
VISION_MODELS = frozenset({DEFAULT_VISION_MODEL})
_MAX_CONCURRENCY_CEILING = 16
_ON = frozenset({"1", "true", "on", "yes"})
_OFF = frozenset({"", "0", "false", "off", "no"})
_PROJECT_KEYS = frozenset(
    {"enabled", "tasks", "vision", "text_model", "vision_model", "max_calls_per_session"}
)


def switch_on(value: str | None) -> bool:
    return str(value or "").strip().lower() in _ON


def hard_off(value: str | None) -> bool:
    """``CDM_IR_REAL_LLM_DISABLED`` semantics of ``cdm_ir.llm.runtime``."""

    return str(value or "").strip().lower() not in _OFF


@dataclass(frozen=True, slots=True)
class ProjectAssistSettings:
    """The ``assist`` block of ``settings/project.json``."""

    enabled: bool | None = None  # only True lets the project run assist tasks
    tasks: Mapping[str, bool] = field(default_factory=dict)
    vision: bool | None = None  # images go to the model only when this is true
    text_model: str | None = None
    vision_model: str | None = None
    max_calls_per_session: int | None = None

    @classmethod
    def from_mapping(cls, block: Mapping[str, Any] | None) -> "ProjectAssistSettings":
        """Strict parse; ValueError on unknown keys or wrong types."""

        block = dict(block or {})
        unknown = set(block) - _PROJECT_KEYS
        if unknown:
            raise ValueError(f"unknown assist settings {sorted(unknown)}")
        for key in ("enabled", "vision"):
            if block.get(key) is not None and not isinstance(block[key], bool):
                raise ValueError(f"assist.{key} must be true or false")
        tasks = block.get("tasks") or {}
        if not isinstance(tasks, Mapping) or not all(
            isinstance(name, str) and isinstance(value, bool) for name, value in tasks.items()
        ):
            raise ValueError("assist.tasks must map task ids to true or false")
        for key in ("text_model", "vision_model"):
            if block.get(key) is not None and (
                not isinstance(block[key], str) or not block[key].strip()
            ):
                raise ValueError(f"assist.{key} must be a model name")
        limit = block.get("max_calls_per_session")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 0):
            raise ValueError("assist.max_calls_per_session must be an integer >= 0")
        return cls(
            enabled=block.get("enabled"),
            tasks=dict(tasks),
            vision=block.get("vision"),
            text_model=block.get("text_model"),
            vision_model=block.get("vision_model"),
            max_calls_per_session=limit,
        )


@dataclass(frozen=True, slots=True)
class AssistConfig:
    assist_enabled: bool = False  # CDM_IR_ASSIST, default off
    real_llm_disabled: bool = False  # CDM_IR_REAL_LLM_DISABLED
    project: ProjectAssistSettings = field(default_factory=ProjectAssistSettings)
    project_error: str | None = None  # unreadable project block: assist stays off
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY  # CDM_IR_ASSIST_MAX_CONCURRENCY
    trace: bool = False  # CDM_IR_ASSIST_TRACE: full prompt/response under the trace dir
    record: bool = False  # CDM_IR_ASSIST_RECORD: replay helpers record instead of replaying
    vision_models: frozenset[str] = VISION_MODELS

    @classmethod
    def offline_default(cls) -> "AssistConfig":
        """What a runner without a config uses for replay and scripted providers:
        assist, project and vision on. Real providers always need a config."""

        return cls(assist_enabled=True, project=ProjectAssistSettings(enabled=True, vision=True))

    def task_enabled(self, task_id: str, *, enabled_by_default: bool) -> bool:
        explicit = self.project.tasks.get(task_id)
        return bool(enabled_by_default) if explicit is None else explicit

    def unknown_tasks(self, known: Iterable[str]) -> tuple[str, ...]:
        """Task ids in the project's ``tasks`` map that ``known`` does not list (typos)."""

        known = set(known)
        return tuple(sorted(task_id for task_id in self.project.tasks if task_id not in known))

    def disabled_reason(
        self,
        task_id: str,
        *,
        enabled_by_default: bool,
        offline_provider: bool = False,
        needs_vision: bool = False,
        registered: bool = True,
    ) -> OutcomeReason | None:
        """First switch that blocks this task, or None when it may run.

        ``registered=False`` (a registry was supplied and does not list this
        task id and prompt version) is ``task_disabled`` whatever the project's
        ``tasks`` map says.
        """

        if self.real_llm_disabled and not offline_provider:
            return OutcomeReason.REAL_LLM_DISABLED
        if not self.assist_enabled:
            return OutcomeReason.ASSIST_OFF
        if self.project_error is not None:
            return OutcomeReason.PROJECT_SETTINGS_INVALID
        if self.project.enabled is not True:
            return OutcomeReason.PROJECT_DISABLED
        if not registered or not self.task_enabled(task_id, enabled_by_default=enabled_by_default):
            return OutcomeReason.TASK_DISABLED
        if needs_vision and self.project.vision is not True:
            return OutcomeReason.VISION_DISABLED
        return None

    def vision_model_allowed(self, model: str) -> bool:
        if model not in self.vision_models:
            return False
        return self.project.vision_model is None or model == self.project.vision_model

    @property
    def text_model(self) -> str:
        return self.project.text_model or DEFAULT_TEXT_MODEL

    @property
    def vision_model(self) -> str:
        return self.project.vision_model or DEFAULT_VISION_MODEL

    @property
    def max_tool_calls_per_session(self) -> int:
        limit = self.project.max_calls_per_session
        return SESSION_MAX_TOOL_CALLS if limit is None else limit

    def new_session_quota(self, level: str = "off") -> SessionQuota:
        """Quota for one agent session, honouring ``assist.max_calls_per_session``; ``level``
        is the highest thinking level its tasks run at (``LEVEL_BUDGETS[level].session_s``)."""

        return SessionQuota(
            max_tool_calls=self.max_tool_calls_per_session,
            max_seconds=max(SESSION_MAX_SECONDS, level_budget(level).session_s),
        )


def resolve_max_concurrency(environ: Mapping[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    try:
        value = int(str(env.get(MAX_CONCURRENCY_ENV, DEFAULT_MAX_CONCURRENCY)).strip())
    except ValueError:
        value = DEFAULT_MAX_CONCURRENCY
    return max(1, min(value, _MAX_CONCURRENCY_CEILING))


def read_project_assist_block(project_settings_path: str | Path) -> Mapping[str, Any]:
    """The ``assist`` block of a project settings file; {} when file or block is absent."""

    path = Path(project_settings_path)
    if not path.is_file():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise ValueError("project settings must be a JSON object")
    block = payload.get("assist")
    if block is None:
        return {}
    if not isinstance(block, Mapping):
        raise ValueError("assist settings must be a JSON object")
    return block


def resolve_assist_config(
    environ: Mapping[str, str] | None = None,
    *,
    project_block: Mapping[str, Any] | None = None,
    project_settings_path: str | Path | None = None,
) -> AssistConfig:
    """Read the switches. Never raises: a bad project block keeps assist off for the project,
    and so does an absent one (opt-in)."""

    env = os.environ if environ is None else environ
    project = ProjectAssistSettings()
    project_error: str | None = None
    try:
        block = project_block
        if block is None and project_settings_path is not None:
            block = read_project_assist_block(project_settings_path)
        project = ProjectAssistSettings.from_mapping(block)
    except Exception as error:  # noqa: BLE001 - RecursionError, MemoryError…: assist stays off
        project_error = f"{type(error).__name__}: {error}"[:200]
    return AssistConfig(
        assist_enabled=switch_on(env.get(ASSIST_ENV)),
        real_llm_disabled=hard_off(env.get(REAL_LLM_DISABLED_ENV)),
        project=project,
        project_error=project_error,
        max_concurrency=resolve_max_concurrency(env),
        trace=switch_on(env.get(TRACE_ENV)),
        record=switch_on(env.get(RECORD_ENV)),
    )


__all__ = [
    "ASSIST_ENV",
    "AssistConfig",
    "DEFAULT_MAX_CONCURRENCY",
    "DEFAULT_TEXT_MODEL",
    "DEFAULT_VISION_MODEL",
    "MAX_CONCURRENCY_ENV",
    "ProjectAssistSettings",
    "REAL_LLM_DISABLED_ENV",
    "RECORD_ENV",
    "TRACE_ENV",
    "VISION_MODELS",
    "hard_off",
    "read_project_assist_block",
    "resolve_assist_config",
    "resolve_max_concurrency",
    "switch_on",
]
