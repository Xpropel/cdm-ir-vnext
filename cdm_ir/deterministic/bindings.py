"""Closed-path argument templating for playbook steps. No eval."""

from __future__ import annotations

import re
from typing import Any, Mapping

from .playbook import PlaybookState, StepRecord


class MissingBinding(LookupError):
    """A required $steps / $commit / $bindings / $playbook path is absent."""


_COMPARE = re.compile(
    r"^(?P<path>\$[A-Za-z0-9_.\-\[\]]+)(?P<op>>=|<=|==|!=|>|<)(?P<rhs>.+)$"
)
_INDEX = re.compile(r"^\[(\d+)\]$")
_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\[\d+\]")


def resolve_arguments(value: Any, state: PlaybookState) -> Any:
    if isinstance(value, str) and value.startswith("$"):
        return resolve_path(value, state)
    if isinstance(value, Mapping):
        return {str(key): resolve_arguments(item, state) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_arguments(item, state) for item in value]
    if isinstance(value, tuple):
        return [resolve_arguments(item, state) for item in value]
    return value


def resolve_path(expression: str, state: PlaybookState) -> Any:
    text = expression.strip()
    if text == "$assemble":
        raise MissingBinding("$assemble is not a value path")
    if text.startswith("$steps."):
        return _resolve_steps(text[len("$steps."):], state)
    if text.startswith("$bindings."):
        name = text[len("$bindings."):]
        if name not in state.bindings:
            raise MissingBinding(text)
        return state.bindings[name]
    if text.startswith("$commit."):
        field = text[len("$commit."):]
        commit = {
            "canonical_ref": state.commit_canonical_ref,
            "accepted": state.commit_outcome == "accepted",
        }
        if field not in commit:
            raise MissingBinding(text)
        return commit[field]
    if text.startswith("$playbook."):
        field = text[len("$playbook."):]
        playbook = {"search_text": state.search_text}
        if field not in playbook:
            raise MissingBinding(text)
        return playbook[field]
    raise MissingBinding(text)


def evaluate_when(when: str | None, state: PlaybookState) -> bool:
    if when is None or str(when).strip() in {"", "true"}:
        return True
    text = str(when).strip()
    matched = _COMPARE.match(text)
    if matched:
        try:
            left = resolve_path(matched.group("path"), state)
        except MissingBinding:
            return False
        return _compare(left, matched.group("op"), matched.group("rhs").strip())
    try:
        value = resolve_path(text, state)
    except MissingBinding:
        return False
    return _truthy(value)


def apply_bind(step_bind: Mapping[str, str], record: StepRecord, state: PlaybookState) -> None:
    for source, name in step_bind.items():
        if source == "emitted_fact_refs":
            state.bindings[name] = list(record.emitted_fact_refs)
            continue
        try:
            state.bindings[name] = _walk(
                {"result": dict(record.result), "emitted_fact_refs": list(record.emitted_fact_refs)},
                source,
            )
        except MissingBinding:
            state.bindings[name] = None


def _resolve_steps(rest: str, state: PlaybookState) -> Any:
    tokens = _TOKEN.findall(rest)
    if not tokens:
        raise MissingBinding(f"$steps.{rest}")
    step_id = tokens[0]
    record = state.steps.get(step_id)
    if record is None:
        raise MissingBinding(f"$steps.{step_id}")
    root: Any = {
        "result": dict(record.result),
        "emitted_fact_refs": list(record.emitted_fact_refs),
    }
    return _walk_tokens(root, tokens[1:], f"$steps.{rest}")


def _walk(root: Any, path: str) -> Any:
    tokens = _TOKEN.findall(path)
    if not tokens:
        raise MissingBinding(path)
    return _walk_tokens(root, tokens, path)


def _walk_tokens(current: Any, tokens: list[str], expression: str) -> Any:
    for token in tokens:
        index = _INDEX.match(token)
        if index:
            position = int(index.group(1))
            if not isinstance(current, (list, tuple)) or position >= len(current):
                raise MissingBinding(expression)
            current = current[position]
            continue
        if not isinstance(current, Mapping) or token not in current:
            raise MissingBinding(expression)
        current = current[token]
    return current


def _compare(left: Any, op: str, raw_right: str) -> bool:
    right: Any = raw_right
    if re.fullmatch(r"-?\d+", raw_right):
        right = int(raw_right)
        if isinstance(left, (list, tuple)):
            left = len(left)
    elif re.fullmatch(r"-?\d+\.\d+", raw_right):
        right = float(raw_right)
    elif raw_right in {"true", "false"}:
        right = raw_right == "true"
    if op == ">=":
        return left >= right
    if op == "<=":
        return left <= right
    if op == ">":
        return left > right
    if op == "<":
        return left < right
    if op == "!=":
        return left != right
    return left == right


def _truthy(value: Any) -> bool:
    if value is None or value is False:
        return False
    if value == 0 or value == "" or value == () or value == [] or value == {}:
        return False
    return True


__all__ = [
    "MissingBinding",
    "apply_bind",
    "evaluate_when",
    "resolve_arguments",
    "resolve_path",
]
