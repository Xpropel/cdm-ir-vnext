"""Assist task registry (§3.2, §3.14).

Registration is explicit: a task module exposes its task object (and usually a
``register(registry)`` function) and the capability layer calls it at start-up.
Importing a task module registers nothing, and there is no global registry.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Mapping

from jsonschema.exceptions import SchemaError, best_match
from jsonschema.validators import Draft202012Validator, validator_for

from .budget import THINKING_LEVELS
from .contract import AssistRequestError, AssistTask, plain
from .verify import find_forbidden_content


_TASK_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")


def validate_task(task: Any) -> None:
    """Raise ``AssistRequestError`` unless ``task`` satisfies the ``AssistTask`` protocol."""

    task_id = getattr(task, "task_id", None)
    if not isinstance(task_id, str) or not _TASK_ID_RE.match(task_id):
        raise AssistRequestError(
            f"task_id must look like 'family.name' (lowercase, dotted), got {task_id!r}"
        )
    version = getattr(task, "prompt_version", None)
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        raise AssistRequestError(f"{task_id}: prompt_version must be a short version tag")
    rules_version = getattr(task, "rules_version", None)
    if rules_version is not None and (
        not isinstance(rules_version, str) or not _VERSION_RE.match(rules_version)
    ):
        raise AssistRequestError(f"{task_id}: rules_version must be a short version tag or None")
    if getattr(task, "thinking", "off") not in THINKING_LEVELS:
        raise AssistRequestError(f"{task_id}: thinking must be one of {', '.join(THINKING_LEVELS)}")
    if not isinstance(getattr(task, "instructions", None), str) or not task.instructions.strip():
        raise AssistRequestError(f"{task_id}: instructions must be a non-empty string")
    if not callable(getattr(task, "verify", None)):
        raise AssistRequestError(f"{task_id}: verify(answer, candidates) is required")
    schema = getattr(task, "answer_schema", None)
    if not isinstance(schema, Mapping) or not schema:
        raise AssistRequestError(f"{task_id}: answer_schema must be a non-empty JSON Schema")
    validator_class = validator_for(schema, default=Draft202012Validator)
    try:
        validator_class.check_schema(schema)
    except SchemaError as error:
        raise AssistRequestError(f"{task_id}: invalid answer_schema: {error.message}") from error
    example = getattr(task, "answer_example", None)
    if example is not None:
        problem = best_match(validator_class(schema).iter_errors(plain(example)))
        if problem is not None:
            raise AssistRequestError(
                f"{task_id}: answer_example does not match answer_schema: {problem.message}"
            )
        if find_forbidden_content(plain(example)) is not None:
            raise AssistRequestError(f"{task_id}: answer_example contains coordinate-like content")


@dataclass(frozen=True, slots=True)
class RegisteredTask:
    task: AssistTask
    enabled_by_default: bool = False  # new tasks stay off until they pass their gate (§5.2)
    vision: bool = False  # sends images
    scope: str | None = None  # e.g. "facts", "project", "drawing" (assist.resolve routing)
    routes: tuple[str, ...] = ()  # extractor ids whose candidates this task resolves
    builder: Callable[..., Any] | None = None  # pure candidate builder supplied by the task module
    description: str = ""

    @property
    def task_id(self) -> str:
        return self.task.task_id

    @property
    def prompt_version(self) -> str:
        return self.task.prompt_version


class AssistRegistry:
    """Closed set of assist tasks known to one process. Thread-safe."""

    def __init__(self) -> None:
        self._entries: dict[str, RegisteredTask] = {}
        self._routes: dict[str, str] = {}
        self._lock = threading.Lock()

    def register(
        self,
        task: AssistTask,
        *,
        enabled_by_default: bool | None = None,
        vision: bool = False,
        scope: str | None = None,
        routes: tuple[str, ...] | list[str] = (),
        builder: Callable[..., Any] | None = None,
        description: str = "",
        replace: bool = False,
    ) -> RegisteredTask:
        validate_task(task)
        if enabled_by_default is None:
            enabled_by_default = bool(getattr(task, "enabled_by_default", False))
        entry = RegisteredTask(
            task=task,
            enabled_by_default=bool(enabled_by_default),
            vision=bool(vision),
            scope=scope,
            routes=tuple(str(route) for route in routes),
            builder=builder,
            description=description,
        )
        with self._lock:
            previous = self._entries.get(task.task_id)
            if previous is not None and not replace:
                raise ValueError(
                    f"assist task {task.task_id!r} is already registered "
                    f"(prompt version {previous.prompt_version})"
                )
            for route in entry.routes:
                owner = self._routes.get(route)
                if owner is not None and owner != task.task_id:
                    raise ValueError(f"route {route!r} already belongs to {owner!r}")
            if previous is not None:
                for route in previous.routes:
                    self._routes.pop(route, None)
            self._entries[task.task_id] = entry
            for route in entry.routes:
                self._routes[route] = task.task_id
        return entry

    def get(self, task_id: str) -> RegisteredTask:
        entry = self.find(task_id)
        if entry is None:
            raise KeyError(f"unknown assist task {task_id!r}; known: {list(self.task_ids())}")
        return entry

    def find(self, task_id: str) -> RegisteredTask | None:
        with self._lock:
            return self._entries.get(task_id)

    def route(self, extractor_id: str) -> RegisteredTask | None:
        with self._lock:
            task_id = self._routes.get(extractor_id)
            return self._entries.get(task_id) if task_id is not None else None

    def entry_for(self, task: AssistTask) -> RegisteredTask | None:
        """The entry of ``task`` when its id is registered with the same prompt version."""

        entry = self.find(getattr(task, "task_id", ""))
        if entry is None or entry.prompt_version != getattr(task, "prompt_version", None):
            return None
        return entry

    def is_registered(self, task: AssistTask) -> bool:
        return self.entry_for(task) is not None

    def enabled_by_default(self, task: AssistTask) -> bool:
        """Registry flag of a registered task (same prompt version), else False."""

        entry = self.entry_for(task)
        return entry.enabled_by_default if entry is not None else False

    def task_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._entries))

    def __contains__(self, task_id: object) -> bool:
        with self._lock:
            return task_id in self._entries

    def __iter__(self) -> Iterator[RegisteredTask]:
        with self._lock:
            entries = [self._entries[key] for key in sorted(self._entries)]
        return iter(entries)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


__all__ = ["AssistRegistry", "RegisteredTask", "validate_task"]
