"""Allowlisted tool execution with input/output validation and complete call records."""

from __future__ import annotations

import json
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from typing import Any

from jsonschema import Draft202012Validator

from cdm_ir.harness.runtime import extract_fact_refs

from .context import CapabilityContext
from .envelope import (
    from_executor_payload,
    is_envelope,
    is_envelope_schema,
    size_narrowing_advice,
)
from .models import (
    GroundedAction,
    ResultSizePolicy,
    ToolCallRecord,
    ToolCallRequest,
    payload_hash,
    utc_now,
)
from .registry import CapabilityRegistry


FORBIDDEN_TOOL_TOKENS = frozenset(("shell", "bash", "command", "filesystem", "file_path", "python_eval"))
FORBIDDEN_PARAMETER_KEYS = frozenset(
    ("shell", "command", "cmd", "path", "file", "filename", "directory", "python", "code")
)
GROUND_EMIT_TOKENS = frozenset(("ground", "ground_fact", "groundfact"))
_NO_OUTPUT = object()


class ToolRuntimeDenied(RuntimeError):
    def __init__(self, code: str, message: str, record: ToolCallRecord) -> None:
        super().__init__(message)
        self.code = code
        self.record = record


class ResultSizeExceeded(RuntimeError):
    def __init__(self, message: str = "result_size_exceeded") -> None:
        super().__init__(message)


class ToolRuntime:
    def __init__(
        self,
        registry: CapabilityRegistry,
        *,
        approved_ground_writers: frozenset[str] = frozenset(),
    ) -> None:
        self.registry = registry
        self.approved_ground_writers = approved_ground_writers

    def execute(
        self,
        action: GroundedAction,
        context: CapabilityContext | None = None,
    ) -> ToolCallRecord:
        started = utc_now()
        spec = None
        result: Any = _NO_OUTPUT
        try:
            spec, executor = self.registry.resolve(
                action.capability_id, action.capability_version
            )
            bound = context or self._context_from_action(spec, action)
            self._authorize(action, spec)
            Draft202012Validator(spec.input_schema).validate(dict(action.parameters))
            pool = ThreadPoolExecutor(max_workers=1)
            future = pool.submit(executor, dict(action.parameters), bound)
            try:
                result = future.result(timeout=spec.timeout_seconds)
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
            if is_envelope_schema(spec.output_schema) and not is_envelope(result):
                result = from_executor_payload(
                    spec.capability_id, result, arguments=dict(action.parameters),
                )
            Draft202012Validator(spec.output_schema).validate(result)
            result = self._apply_result_size_policy(
                result, spec.result_size_policy,
                capability_id=spec.capability_id, input_schema=spec.input_schema,
            )
        except Exception as exc:
            code = self._error_code(exc)
            recorded_output = None if result is _NO_OUTPUT else self._recordable(result)
            record = ToolCallRecord(
                action_id=action.action_id,
                capability_ref=(spec.ref if spec else
                    f"capability:{action.capability_id}@{action.capability_version}"),
                scope=action.scope.to_record(),
                started_at=started,
                finished_at=utc_now(),
                outcome="denied" if code.startswith("denied_") else "failed",
                input_hash=self._safe_hash(dict(action.parameters)),
                output_hash=None if result is _NO_OUTPUT else self._safe_hash(result),
                allowed_fact_refs=action.allowed_fact_refs,
                context_snapshot_hash=action.context_snapshot_hash,
                error_code=code,
                error_message=str(exc),
                output=recorded_output,
            )
            raise ToolRuntimeDenied(code, str(exc), record) from exc
        return ToolCallRecord(
            action_id=action.action_id,
            capability_ref=spec.ref,
            scope=action.scope.to_record(),
            started_at=started,
            finished_at=utc_now(),
            outcome="succeeded",
            input_hash=payload_hash(dict(action.parameters)),
            output_hash=payload_hash(result),
            allowed_fact_refs=action.allowed_fact_refs,
            context_snapshot_hash=action.context_snapshot_hash,
            output=result,
        )

    def _authorize(self, action: GroundedAction, spec: Any) -> None:
        identity = f"{spec.capability_id} {spec.purpose}".lower()
        if any(token in identity for token in FORBIDDEN_TOOL_TOKENS):
            raise PermissionError("shell, arbitrary file, and dynamic Python tools are forbidden")
        forbidden = self._find_forbidden_keys(action.parameters)
        if forbidden:
            raise PermissionError(f"arbitrary path/shell parameters are forbidden: {sorted(forbidden)}")
        requested_scope = action.scope.to_record()
        supplied = {key for key, value in requested_scope.items() if value is not None}
        if not supplied.issubset(set(spec.scopes)):
            raise PermissionError(
                f"action scope exceeds capability scope: {sorted(supplied - set(spec.scopes))}"
            )
        leaked = extract_fact_refs(action.parameters) - set(action.allowed_fact_refs)
        if leaked:
            raise PermissionError(
                f"fact refs outside allowed closure: {sorted(leaked)}"
            )
        emits_ground = bool({value.lower() for value in spec.emits} & GROUND_EMIT_TOKENS)
        if emits_ground and spec.capability_id not in self.approved_ground_writers:
            raise PermissionError("Ground writes are denied unless explicitly approved")

    def _apply_result_size_policy(
        self,
        result: Any,
        policy: ResultSizePolicy,
        *,
        capability_id: str = "",
        input_schema: Mapping[str, Any] | None = None,
    ) -> Any:
        """Hold one result to ``policy``: items returned and serialized bytes.

        An envelope is measured by ``counts.returned``, the page its executor
        chose; its top-level lists are warnings, hints and ref mirrors. Over
        budget it is never cut, because only the executor can keep its counts,
        page cursor and ref mirrors consistent with what is left: it passes
        whole with a ``result_over_budget`` warning naming what was exceeded.
        A plain result over ``max_items`` has its top-level lists cut and
        labelled ``result_size_truncated``; over ``max_bytes`` alone it is
        flagged the same way as an envelope. ``fail`` raises instead, except
        for plan.intake, which has already written Ground by then.
        """

        encoded = json.dumps(result, ensure_ascii=False, sort_keys=True)
        byte_len = len(encoded.encode("utf-8"))
        envelope = is_envelope(result)
        items = self._returned_count(result) if envelope else self._item_count(result)
        over_items = items > policy.max_items
        if not over_items and byte_len <= policy.max_bytes:
            return result
        if policy.overflow == "fail" and capability_id != "plan.intake":
            raise ResultSizeExceeded(
                f"result_size_exceeded: items={items}/{policy.max_items} "
                f"bytes={byte_len}/{policy.max_bytes}"
            )
        if envelope or not over_items:
            return self._flag_over_budget(result, items, byte_len, policy, input_schema)
        truncated = self._truncate(result, policy.max_items)
        if isinstance(truncated, dict):
            warnings = list(truncated.get("warnings") or [])
            warnings.append("result_size_truncated")
            returned = self._item_count(truncated)
            counts = dict(truncated.get("counts") or {})
            counts["returned"] = returned
            counts["truncated"] = True
            counts["total"] = items
            truncated = {**truncated, "warnings": warnings, "counts": counts}
        return truncated

    @staticmethod
    def _flag_over_budget(
        result: Any,
        items: int,
        byte_len: int,
        policy: ResultSizePolicy,
        input_schema: Mapping[str, Any] | None,
    ) -> Any:
        if not isinstance(result, dict):
            return result
        over = []
        if items > policy.max_items:
            over.append(f"返回 {items} 条（单次上限 {policy.max_items} 条）")
        if byte_len > policy.max_bytes:
            over.append(f"共 {byte_len} 字节（单次上限 {policy.max_bytes} 字节）")
        advice = size_narrowing_advice(input_schema)
        warning = (
            f"result_over_budget：本次结果{'、'.join(over)}，超出该工具的单次结果预算；"
            "内容已全部返回，未截断。"
            + (f"需要更小的结果时请{advice}。" if advice else "")
        )
        return {**result, "warnings": [*(result.get("warnings") or ()), warning]}

    @staticmethod
    def _returned_count(envelope: Mapping[str, Any]) -> int:
        counts = envelope.get("counts")
        returned = counts.get("returned") if isinstance(counts, Mapping) else None
        if isinstance(returned, int) and not isinstance(returned, bool):
            return returned
        return 0

    @classmethod
    def _item_count(cls, value: Any) -> int:
        if isinstance(value, list):
            return len(value)
        if isinstance(value, dict):
            lengths = [len(item) for item in value.values() if isinstance(item, list)]
            return max(lengths, default=0)
        return 0

    @classmethod
    def _truncate(cls, value: Any, max_items: int) -> Any:
        if isinstance(value, list):
            return value[:max_items]
        if isinstance(value, dict):
            return {
                key: (item[:max_items] if isinstance(item, list) else item)
                for key, item in value.items()
            }
        return value

    @staticmethod
    def _context_from_action(spec: Any, action: GroundedAction) -> CapabilityContext:
        request = ToolCallRequest(
            action_id=action.action_id,
            capability_id=action.capability_id,
            capability_version=action.capability_version,
            goal_ref=action.goal,
            skill_ref=action.skill_ref,
            scope_refs=tuple(
                str(item) for item in action.scope.to_record().values() if item
            ),
            allowed_fact_refs=action.allowed_fact_refs,
            context_snapshot_hash=action.context_snapshot_hash,
            arguments=action.parameters,
            permission_header_hash=action.permission_header_hash,
        )
        return CapabilityContext(
            spec=spec,
            action=action,
            request=request,
            scope=action.scope,
            allowed_fact_refs=action.allowed_fact_refs,
            session_ref=action.session_ref,
        )

    @classmethod
    def _find_forbidden_keys(cls, value: Any) -> set[str]:
        found: set[str] = set()
        if isinstance(value, dict):
            for key, child in value.items():
                normalized = str(key).lower()
                if normalized in FORBIDDEN_PARAMETER_KEYS or normalized.endswith("_path"):
                    found.add(str(key))
                found.update(cls._find_forbidden_keys(child))
        elif isinstance(value, (list, tuple)):
            for child in value:
                found.update(cls._find_forbidden_keys(child))
        return found

    @staticmethod
    def _error_code(exc: Exception) -> str:
        if isinstance(exc, ResultSizeExceeded):
            return "result_size_exceeded"
        if isinstance(exc, KeyError):
            text = str(exc).casefold()
            if "unknown capability" in text:
                return "denied_unknown_tool"
            if "token" in text or "context" in text:
                return "unknown_context"
            return "denied_unknown_tool"
        if isinstance(exc, PermissionError):
            if "capability_not_enabled" in str(exc):
                return "capability_not_enabled"
            return "denied_policy"
        if isinstance(exc, FutureTimeout):
            return "execution_timeout"
        if exc.__class__.__module__.startswith("jsonschema"):
            return "schema_validation_failed"
        return "execution_failed"

    @staticmethod
    def _safe_hash(value: Any) -> str:
        try:
            return payload_hash(value)
        except (TypeError, ValueError):
            return payload_hash({"unserializable_repr": repr(value)})

    @staticmethod
    def _recordable(value: Any) -> Any:
        try:
            payload_hash(value)
        except (TypeError, ValueError):
            return {"unserializable_repr": repr(value)}
        return value
