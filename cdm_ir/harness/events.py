"""Authoritative append-only session event ledger and deterministic replay."""

from __future__ import annotations

import fcntl
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Mapping

from cdm_ir.kernel import canonical_hash, normalize_refs

from .contracts import (
    ContextSnapshot,
    ModelRequest,
    PermissionHeader,
    RequestHeader,
    json_plain,
    reject_hidden_reasoning,
    reject_media,
)


class EventType(str, Enum):
    REQUEST_HEADER = "request_header"
    CONTEXT_SNAPSHOT = "context_snapshot"
    MODEL_REQUEST = "model_request"
    MODEL_RESPONSE = "model_response"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    DRAFT_CREATED = "draft_created"
    VALIDATION = "validation"
    DECISION = "decision"
    COMMIT = "commit"
    ANSWER = "answer"
    ERROR = "error"
    COMPACTION_CHECKPOINT = "compaction_checkpoint"
    PLAN_CREATED = "plan_created"
    STAGE_TRANSITION = "stage_transition"


@dataclass(frozen=True, slots=True)
class SessionEvent:
    event_id: str
    session_id: str
    sequence: int
    turn_id: str
    step_id: str
    event_type: EventType
    timestamp: str
    payload: Mapping[str, Any]
    previous_event_hash: str | None
    event_hash: str

    def to_dict(self, *, include_hash: bool = True) -> dict[str, Any]:
        value = {
            "event_id": self.event_id,
            "session_id": self.session_id,
            "sequence": self.sequence,
            "turn_id": self.turn_id,
            "step_id": self.step_id,
            "event_type": self.event_type.value,
            "timestamp": self.timestamp,
            "payload": json_plain(self.payload),
            "previous_event_hash": self.previous_event_hash,
        }
        if include_hash:
            value["event_hash"] = self.event_hash
        return value

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "SessionEvent":
        event = cls(
            event_id=str(value["event_id"]),
            session_id=str(value["session_id"]),
            sequence=int(value["sequence"]),
            turn_id=str(value["turn_id"]),
            step_id=str(value["step_id"]),
            event_type=EventType(str(value["event_type"])),
            timestamp=str(value["timestamp"]),
            payload=dict(value.get("payload") or {}),
            previous_event_hash=value.get("previous_event_hash"),
            event_hash=str(value["event_hash"]),
        )
        if canonical_hash(event.to_dict(include_hash=False)) != event.event_hash:
            raise ValueError(f"session event hash mismatch at {event.event_id}")
        return event


class SessionEventStore:
    """Single-line, locked, fsync'd session history; never an optional side channel."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()
        # session_id → (last sequence, last event_hash), trusted only while the
        # stream's fstat signature (taken under the lock) is the one it was built
        # or advanced at; any other writer moves it and forces a full re-scan.
        self._heads: tuple[tuple[int, ...], dict[str, tuple[int, str]]] | None = None

    def append(
        self,
        *,
        session_id: str,
        turn_id: str,
        step_id: str,
        event_type: EventType,
        payload: Mapping[str, Any],
    ) -> SessionEvent:
        if not all(value.strip() for value in (session_id, turn_id, step_id)):
            raise ValueError("session_id, turn_id, and step_id are required")
        reject_media(payload)
        reject_hidden_reasoning(payload)
        json_plain(payload)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.path, os.O_CREAT | os.O_APPEND | os.O_RDWR, 0o644)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            before = _descriptor_signature(descriptor)
            cached = self._heads
            if cached is not None and cached[0] == before:
                heads = cached[1]
            else:
                events = self._read_and_recover_descriptor(descriptor)
                self._validate_stream(events)
                heads = {event.session_id: (event.sequence, event.event_hash) for event in events}
                before = _descriptor_signature(descriptor)
            last_sequence, previous_hash = heads.get(session_id, (0, None))
            sequence = last_sequence + 1
            timestamp = datetime.now(timezone.utc).isoformat()
            incomplete = SessionEvent(
                event_id=f"{session_id}:{sequence:08d}",
                session_id=session_id,
                sequence=sequence,
                turn_id=turn_id,
                step_id=step_id,
                event_type=event_type,
                timestamp=timestamp,
                payload=dict(json_plain(payload)),
                previous_event_hash=previous_hash,
                event_hash="",
            )
            event = SessionEvent(
                event_id=incomplete.event_id,
                session_id=incomplete.session_id,
                sequence=incomplete.sequence,
                turn_id=incomplete.turn_id,
                step_id=incomplete.step_id,
                event_type=incomplete.event_type,
                timestamp=incomplete.timestamp,
                payload=incomplete.payload,
                previous_event_hash=incomplete.previous_event_hash,
                event_hash=canonical_hash(incomplete.to_dict(include_hash=False)),
            )
            raw = json.dumps(event.to_dict(), ensure_ascii=False, separators=(",", ":")) + "\n"
            encoded = raw.encode("utf-8")
            pending = memoryview(encoded)
            while pending:
                pending = pending[os.write(descriptor, pending) :]
            os.fsync(descriptor)
            after = _descriptor_signature(descriptor)
            if after[:2] == before[:2] and after[2] == before[2] + len(encoded):
                self._heads = (after, {**heads, session_id: (sequence, event.event_hash)})
            else:
                self._heads = None
            return event
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    def iter_events(self, session_id: str | None = None) -> Iterable[SessionEvent]:
        if not self.path.is_file():
            return
        descriptor = os.open(self.path, os.O_RDWR)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            events = self._read_and_recover_descriptor(descriptor)
            self._validate_stream(events)
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)
        for event in events:
            if session_id is None or event.session_id == session_id:
                yield event

    def append_compaction_checkpoint(
        self,
        *,
        session_id: str,
        turn_id: str,
        step_id: str,
        reconstruction_state: Mapping[str, Any],
    ) -> SessionEvent:
        prior = list(self.iter_events(session_id))
        if not prior:
            raise ValueError("cannot compact an empty session")
        return self.append(
            session_id=session_id,
            turn_id=turn_id,
            step_id=step_id,
            event_type=EventType.COMPACTION_CHECKPOINT,
            payload={
                "covers_through_sequence": prior[-1].sequence,
                "covers_through_event_hash": prior[-1].event_hash,
                "reconstruction_state": json_plain(reconstruction_state),
                "original_events_retained": True,
            },
        )

    @staticmethod
    def _read_and_recover_descriptor(descriptor: int) -> list[SessionEvent]:
        os.lseek(descriptor, 0, os.SEEK_SET)
        chunks: list[bytes] = []
        while True:
            chunk = os.read(descriptor, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        raw = b"".join(chunks)
        if raw and not raw.endswith(b"\n"):
            boundary = raw.rfind(b"\n") + 1
            os.ftruncate(descriptor, boundary)
            os.fsync(descriptor)
            raw = raw[:boundary]
        events: list[SessionEvent] = []
        for line_number, line in enumerate(raw.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                events.append(SessionEvent.from_dict(json.loads(line)))
            except Exception as error:
                raise ValueError(f"corrupt completed event line {line_number}: {error}") from error
        return events

    @staticmethod
    def _validate_stream(events: list[SessionEvent]) -> None:
        sessions: dict[str, list[SessionEvent]] = {}
        for event in events:
            sessions.setdefault(event.session_id, []).append(event)
        for session_id, stream in sessions.items():
            previous_hash = None
            for expected, event in enumerate(stream, start=1):
                if event.sequence != expected:
                    raise ValueError(f"non-contiguous event sequence in session {session_id}")
                if event.previous_event_hash != previous_hash:
                    raise ValueError(f"broken event hash chain in session {session_id}")
                previous_hash = event.event_hash


def _descriptor_signature(descriptor: int) -> tuple[int, ...]:
    stat = os.fstat(descriptor)
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


class ReplayEngine:
    """Rebuild explicit model-visible state without storing private reasoning."""

    def __init__(self, store: SessionEventStore) -> None:
        self.store = store

    def request_header(
        self, session_id: str, turn_id: str | None = None
    ) -> RequestHeader:
        matches = [
            item for item in self.store.iter_events(session_id)
            if item.event_type is EventType.REQUEST_HEADER
            and (turn_id is None or item.turn_id == turn_id)
        ]
        if not matches:
            raise KeyError("request header not found")
        return RequestHeader.from_dict(matches[-1].payload["request_header"])

    def context_snapshot(self, session_id: str, snapshot_hash: str | None = None) -> ContextSnapshot:
        events = [
            item for item in self.store.iter_events(session_id)
            if item.event_type is EventType.CONTEXT_SNAPSHOT
        ]
        if snapshot_hash is not None:
            events = [
                item for item in events
                if item.payload.get("context_snapshot", {}).get("snapshot_hash") == snapshot_hash
            ]
        if not events:
            raise KeyError("context snapshot not found")
        return ContextSnapshot.from_dict(events[-1].payload["context_snapshot"])

    def model_request(
        self, session_id: str, step_id: str, turn_id: str | None = None
    ) -> ModelRequest:
        matches = [
            item for item in self.store.iter_events(session_id)
            if item.event_type is EventType.MODEL_REQUEST and item.step_id == step_id
            and (turn_id is None or item.turn_id == turn_id)
        ]
        if not matches:
            raise KeyError(f"model request not found for step {step_id!r}")
        return ModelRequest.from_dict(matches[-1].payload["model_request"])

    def reconstruct_model_input(
        self, session_id: str, step_id: str, turn_id: str | None = None
    ) -> dict[str, Any]:
        request = self.model_request(session_id, step_id, turn_id)
        snapshot = self.context_snapshot(session_id, request.context_snapshot_hash)
        permission = PermissionHeader.from_dict(snapshot.permission_header)
        if request.permission_header_hash != permission.header_hash:
            raise ValueError("model request and context snapshot permission headers differ")
        plans = [
            item for item in self.store.iter_events(session_id)
            if item.event_type is EventType.PLAN_CREATED and item.turn_id == request.turn_id
        ]
        if not plans:
            raise ValueError("model request has no recorded structured plan")
        plan = dict(plans[-1].payload.get("plan") or {})
        plan_hash = str(plan.pop("plan_hash", ""))
        if canonical_hash(plan) != plan_hash:
            raise ValueError("recorded structured plan hash mismatch")
        if plan.get("permission_header_hash") != permission.header_hash:
            raise ValueError("plan and context snapshot permission headers differ")
        if plan.get("closed_policy") != _closed_policy(permission):
            raise ValueError("plan closed policy differs from its permission header")
        return {
            "request_header": self.request_header(session_id, request.turn_id).to_dict(),
            "context_snapshot": snapshot.to_dict(),
            "model_config": request.config.to_dict(),
            "tool_schemas": [tool.to_dict() for tool in request.tools],
            "messages": [message.to_dict() for message in request.messages],
            "response_schema": dict(request.response_schema),
            "permission_header": permission.to_dict(),
            "permission_header_hash": permission.header_hash,
            "permission_chain_verified": True,
        }

    def answer_evidence_closure(
        self, session_id: str, turn_id: str | None = None
    ) -> dict[str, Any]:
        """Close one terminal answer against the exact snapshot visible in its session."""

        events = [
            event for event in self.store.iter_events(session_id)
            if turn_id is None or event.turn_id == turn_id
        ]
        answers = [event for event in events if event.event_type is EventType.ANSWER]
        if len(answers) != 1:
            raise ValueError("session turn must contain exactly one terminal answer")
        answer_event = answers[0]
        requests = [
            event for event in events
            if event.event_type is EventType.MODEL_REQUEST
            and event.sequence < answer_event.sequence
        ]
        if not requests:
            raise ValueError("terminal answer has no preceding model request")
        request = ModelRequest.from_dict(requests[-1].payload["model_request"])
        if request.session_id != session_id or request.turn_id != answer_event.turn_id:
            raise ValueError("model request identity differs from answer session turn")
        header = self.request_header(session_id, answer_event.turn_id)
        if header.session_id != session_id:
            raise ValueError("request header identity differs from its event session")
        snapshot = self.context_snapshot(session_id, request.context_snapshot_hash)
        if (
            snapshot.goal != header.goal
            or dict(snapshot.scope) != header.scope.to_record()
            or snapshot.skill_ids != header.skill_ids
        ):
            raise ValueError("ContextSnapshot authority differs from its request header")
        logged_context_events = [
            event for event in events
            if event.event_type is EventType.CONTEXT_SNAPSHOT
            and event.sequence < requests[-1].sequence
        ]
        context_events = [
            event for event in logged_context_events
            if event.payload.get("context_snapshot", {}).get("snapshot_hash")
            == snapshot.snapshot_hash
        ]
        if not context_events:
            raise ValueError("model-visible snapshot was not logged in the same session turn")

        embedded_snapshots: list[ContextSnapshot] = []
        declared_refs: list[tuple[str, ...]] = []
        for message in request.messages:
            for block in message.content:
                raw_snapshot = block.data.get("context_snapshot")
                if isinstance(raw_snapshot, Mapping):
                    embedded_snapshots.append(ContextSnapshot.from_dict(raw_snapshot))
                raw_refs = block.data.get("allowed_fact_refs")
                if isinstance(raw_refs, (list, tuple)):
                    declared_refs.append(normalize_refs(raw_refs))
        logged_snapshot_hashes = {
            str(event.payload.get("context_snapshot", {}).get("snapshot_hash") or "")
            for event in logged_context_events
        }
        if (
            not embedded_snapshots
            or not any(
                item.snapshot_hash == snapshot.snapshot_hash
                for item in embedded_snapshots
            )
            or any(
                item.snapshot_hash not in logged_snapshot_hashes
                or item.allowed_fact_refs != snapshot.allowed_fact_refs
                for item in embedded_snapshots
            )
        ):
            raise ValueError("model request does not embed its logged ContextSnapshot")
        if not declared_refs or any(
            refs != snapshot.allowed_fact_refs for refs in declared_refs
        ):
            raise ValueError("model-visible fact refs differ from the logged ContextSnapshot")

        answer_refs = normalize_refs(answer_event.payload.get("citations") or ())
        if not set(answer_refs).issubset(snapshot.allowed_fact_refs):
            raise ValueError("answer refs are outside the session-visible ContextSnapshot")
        permission = PermissionHeader.from_dict(snapshot.permission_header)
        required = set(permission.required_evidence)
        satisfied = set(snapshot.satisfied_required_evidence)
        missing = set(snapshot.missing_required_evidence)
        if satisfied | missing != required or satisfied & missing:
            raise ValueError("required evidence does not close within the answer session")
        return {
            "session_id": session_id,
            "turn_id": answer_event.turn_id,
            "context_snapshot_hash": snapshot.snapshot_hash,
            "context_fact_refs": list(snapshot.allowed_fact_refs),
            "session_visible_fact_refs": list(snapshot.allowed_fact_refs),
            "answer_refs": list(answer_refs),
            "required_evidence": list(permission.required_evidence),
            "satisfied_required_evidence": list(snapshot.satisfied_required_evidence),
            "missing_required_evidence": list(snapshot.missing_required_evidence),
            "stop_reason": str(answer_event.payload.get("stop_reason") or ""),
            "context_event_count": len(context_events),
        }

    def playbook_closure(
        self, session_id: str, turn_id: str | None = None
    ) -> dict[str, Any]:
        """Close a deterministic session without the answer-evidence MODEL_REQUEST path."""

        events = [
            event for event in self.store.iter_events(session_id)
            if turn_id is None or event.turn_id == turn_id
        ]
        model_events = [
            event for event in events
            if event.event_type in {EventType.MODEL_REQUEST, EventType.MODEL_RESPONSE}
        ]
        if model_events:
            raise ValueError("deterministic playbook session must not contain model events")
        answers = [event for event in events if event.event_type is EventType.ANSWER]
        if len(answers) != 1:
            raise ValueError("session turn must contain exactly one terminal answer")
        answer_event = answers[0]
        header = self.request_header(session_id, answer_event.turn_id)
        if header.caller_ref != "deterministic_runner":
            raise ValueError("playbook closure requires caller_ref=deterministic_runner")
        snapshots = [
            event for event in events
            if event.event_type is EventType.CONTEXT_SNAPSHOT
        ]
        if not snapshots:
            raise ValueError("playbook session has no context snapshot")
        snapshot = ContextSnapshot.from_dict(
            snapshots[-1].payload["context_snapshot"]
        )
        answer_refs = normalize_refs(answer_event.payload.get("citations") or ())
        if not set(answer_refs).issubset(snapshot.allowed_fact_refs):
            raise ValueError("answer refs are outside the session-visible ContextSnapshot")
        return {
            "session_id": session_id,
            "turn_id": answer_event.turn_id,
            "caller_ref": header.caller_ref,
            "context_snapshot_hash": snapshot.snapshot_hash,
            "context_fact_refs": list(snapshot.allowed_fact_refs),
            "answer_refs": list(answer_refs),
            "stop_reason": str(answer_event.payload.get("stop_reason") or ""),
            "model_event_count": 0,
        }

    def verify_permission_chain(self, session_id: str, turn_id: str) -> bool:
        events = [
            event for event in self.store.iter_events(session_id)
            if event.turn_id == turn_id
        ]
        known_headers: dict[str, PermissionHeader] = {}
        for event in events:
            if event.event_type is EventType.CONTEXT_SNAPSHOT:
                snapshot = ContextSnapshot.from_dict(event.payload["context_snapshot"])
                permission = PermissionHeader.from_dict(snapshot.permission_header)
                known_headers[permission.header_hash] = permission
        if not known_headers:
            raise ValueError("turn has no permission-bearing context snapshot")
        for event in events:
            if event.event_type is EventType.MODEL_REQUEST:
                request = ModelRequest.from_dict(event.payload["model_request"])
                if request.permission_header_hash not in known_headers:
                    raise ValueError("model request uses an unknown permission header")
            elif event.event_type is EventType.PLAN_CREATED:
                plan = dict(event.payload.get("plan") or {})
                plan_hash = str(plan.pop("plan_hash", ""))
                if canonical_hash(plan) != plan_hash:
                    raise ValueError("plan hash mismatch")
                if plan.get("permission_header_hash") not in known_headers:
                    raise ValueError("plan uses an unknown permission header")
                permission = known_headers[str(plan["permission_header_hash"])]
                recorded_policy = dict(plan.get("closed_policy") or {})
                expected_policy = _closed_policy(permission)
                if {key: recorded_policy.get(key) for key in expected_policy} != expected_policy:
                    raise ValueError("plan closed policy differs from permission header")
            elif event.event_type is EventType.TOOL_CALL:
                action = dict(event.payload.get("action") or {})
                action_hash = str(action.pop("action_hash", ""))
                if canonical_hash(action) != action_hash:
                    raise ValueError("tool action hash mismatch")
                if action.get("permission_header_hash") not in known_headers:
                    raise ValueError("tool action uses an unknown permission header")
                permission = known_headers[str(action["permission_header_hash"])]
                if (
                    action.get("goal") != permission.goal
                    or action.get("scope") != dict(permission.scope)
                    or tuple(action.get("allowed_fact_refs") or ())
                    != permission.allowed_fact_refs
                    or tuple(action.get("allowed_capabilities") or ())
                    != permission.allowed_capabilities
                ):
                    raise ValueError("tool action authority differs from permission header")
        return True


def _closed_policy(permission: PermissionHeader) -> dict[str, Any]:
    return {
        "allowed_capabilities": list(permission.allowed_capabilities),
        "allowed_fact_refs": list(permission.allowed_fact_refs),
        "allowed_expansion_refs": list(permission.allowed_expansion_refs),
        "required_evidence": list(permission.required_evidence),
        "required_validators": list(permission.required_validators),
        "scope": dict(permission.scope),
    }
