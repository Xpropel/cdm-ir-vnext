"""Deterministic playbook scheduler. No Provider, no ModelGateway."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from cdm_ir.capabilities.models import ObjectAssemblySpec
from cdm_ir.capabilities.envelope import executor_view, is_envelope
from cdm_ir.harness.admission import admit_emitted_fact_refs, extract_emitted_fact_refs
from cdm_ir.harness.contracts import (
    ContextSnapshot,
    PermissionHeader,
    PlanStep,
    RequestHeader,
    StopReason,
    StructuredPlan,
    ToolCall,
    json_plain,
)
from cdm_ir.harness.events import EventType, SessionEventStore
from cdm_ir.harness.runtime import ToolExecutionRequest, ToolExecutionResult
from cdm_ir.harness.skills import SkillRegistry, SkillStack
from cdm_ir.kernel import canonical_hash

from .bindings import MissingBinding, apply_bind, evaluate_when, resolve_arguments
from .bridge import DeterministicCommitBridge
from .playbook import Playbook, PlaybookState, PlaybookStep, PlaybookStop, StepRecord
from .profile import DeterministicProfile
from .registry import get as get_playbook


AUTH_STOP_CODES = frozenset({
    "capability_outside_permission_header",
    "permission_header_mismatch",
    "invalid_permission_header",
})
TURN_ID = "turn-1"
PAGINATE_MAX_PAGES = 32


@dataclass(frozen=True, slots=True)
class PlaybookRunResult:
    session_id: str
    playbook_id: str
    stop_reason: StopReason
    answer: str
    citations: tuple[str, ...] = ()
    draft: Mapping[str, Any] | None = None
    committed_refs: tuple[str, ...] = ()
    card: Mapping[str, Any] | None = None


class DeterministicRunner:
    """Server-filled ToolExecutionRequest → CapabilityToolPort. Never a model."""

    def __init__(
        self,
        event_store: SessionEventStore,
        skill_registry: SkillRegistry,
        tool_port: Any,
        commit_bridge: DeterministicCommitBridge,
        profile: DeterministicProfile | None = None,
    ) -> None:
        self.events = event_store
        self.skills = skill_registry
        self.tools = tool_port
        self.commit_bridge = commit_bridge
        self.profile = profile or DeterministicProfile()

    def run(
        self,
        header: RequestHeader,
        playbook_id: str,
        *,
        search_text: str | None = None,
    ) -> PlaybookRunResult:
        playbook = get_playbook(playbook_id)
        self._event(header, "goal", EventType.REQUEST_HEADER, {
            "request_header": header.to_dict(),
            "session_kind": self.profile.session_kind,
            "playbook_id": playbook.playbook_id,
            "actor": self.profile.actor,
        })
        skill_ids = header.skill_ids or playbook.default_skill_ids
        object_types = header.allowed_object_types or playbook.allowed_object_types
        try:
            stack = self.skills.compose(skill_ids)
            stack.assert_applicable(header.scope, object_types)
        except (KeyError, ValueError) as error:
            self._event(header, "scope", EventType.ERROR, {
                "category": "skill_not_applicable", "message": str(error),
            })
            return self._answer(
                header, playbook, "scope", StopReason.HUMAN_REVIEW_REQUIRED,
                "请求范围与所选技能不相容，已拒绝执行。", (),
            )
        snapshot, permission = _empty_snapshot(header, stack, playbook)
        self._event(header, "retrieve", EventType.CONTEXT_SNAPSHOT, {
            "context_snapshot": snapshot.to_dict(),
        })
        plan = _playbook_plan(header, playbook, permission)
        self._event(header, "plan", EventType.PLAN_CREATED, {"plan": plan.to_dict()})
        state = PlaybookState(
            playbook=playbook,
            header=header,
            snapshot=snapshot,
            permission=permission,
            search_text=search_text if search_text is not None else playbook.default_search_text,
            resolve_record=getattr(self.tools, "resolve_record", lambda _ref: None),
        )
        for step in playbook.steps:
            stopped = self._run_step(header, playbook, stack, state, step, object_types)
            if stopped is not None:
                return stopped
            if step.step_id == playbook.commit_after:
                committed = self._commit_gate(header, playbook, state)
                if committed is not None:
                    return committed
        citations = _citations(state)
        return self._answer(
            header, playbook, "answer", StopReason.COMPLETED,
            f"deterministic playbook {playbook.playbook_id} completed",
            citations,
            draft=state.draft,
            committed_refs=(
                (state.commit_canonical_ref,) if state.commit_canonical_ref else ()
            ),
            card=state.card,
        )

    def _run_step(
        self,
        header: RequestHeader,
        playbook: Playbook,
        stack: SkillStack,
        state: PlaybookState,
        step: PlaybookStep,
        object_types: tuple[str, ...],
    ) -> PlaybookRunResult | None:
        if not evaluate_when(step.when, state):
            state.steps[step.step_id] = StepRecord(
                step_id=step.step_id, ok=True, skipped=True,
            )
            return None
        try:
            if step.arguments == "$assemble":
                if playbook.assemble is None:
                    raise PlaybookStop(
                        StopReason.TOOL_FAILED,
                        f"playbook {playbook.playbook_id} has no assemble function",
                    )
                assembly = playbook.assemble(state)
                state.assembly = assembly
                arguments: Mapping[str, Any] = assembly.to_dict()
            else:
                arguments = resolve_arguments(step.arguments, state)
        except PlaybookStop as error:
            return self._answer(
                header, playbook, step.step_id, error.reason, error.message,
                _citations(state), draft=state.draft,
                committed_refs=_committed(state),
            )
        except MissingBinding as error:
            if step.on_error == "continue":
                self._event(header, step.step_id, EventType.ERROR, {
                    "category": "missing_binding", "message": str(error),
                    "step_id": step.step_id,
                })
                state.steps[step.step_id] = StepRecord(
                    step_id=step.step_id, ok=False, error_code="missing_binding",
                )
                return None
            return self._answer(
                header, playbook, step.step_id, StopReason.TOOL_FAILED,
                f"playbook step {step.step_id} is missing a required binding",
                _citations(state), draft=state.draft, committed_refs=_committed(state),
            )
        page = 1
        merged_emitted: list[str] = []
        last_view: dict[str, Any] = {}
        last_output: dict[str, Any] = {}
        last_nested: Mapping[str, Any] = {}
        last_result: Any = None
        for _index in range(PAGINATE_MAX_PAGES if step.paginate else 1):
            call_args = dict(arguments)
            if step.paginate:
                call_args["page"] = page
            suffix = f":p{page}" if step.paginate and page > 1 else ""
            call = ToolCall(
                call_id=f"{header.request_id}:{step.step_id}{suffix}",
                tool_name=step.capability_id,
                arguments=call_args,
            )
            action = ToolExecutionRequest(
                call=call,
                session_id=header.session_id,
                turn_id=TURN_ID,
                step_id=step.step_id if page == 1 else f"{step.step_id}:p{page}",
                allowed_fact_refs=state.snapshot.allowed_fact_refs,
                goal=header.goal,
                scope=header.scope,
                allowed_object_types=object_types,
                skill_ref=stack.specs[-1].skill_id + "@" + stack.specs[-1].version,
                context_snapshot_hash=state.snapshot.snapshot_hash,
                permission_header_hash=state.permission.header_hash,
                allowed_capabilities=state.permission.allowed_capabilities,
                permission_header=state.permission.to_dict(),
            )
            self._event(header, step.step_id, EventType.TOOL_CALL, {
                "tool_call": call.to_dict(),
                "attempt": 1,
                "allowed_fact_refs": list(state.snapshot.allowed_fact_refs),
                "action": action.to_dict(),
            })
            try:
                result = self.tools.execute(action)
            except Exception as error:
                self._event(header, step.step_id, EventType.ERROR, {
                    "category": "tool_runtime_failed",
                    "message": str(error),
                    "action_hash": action.action_hash,
                })
                return self._answer(
                    header, playbook, step.step_id, StopReason.TOOL_FAILED,
                    f"受控工具 {call.tool_name} 异常失败，未产生推测结果。",
                    _citations(state), draft=state.draft, committed_refs=_committed(state),
                )
            self._event(header, step.step_id, EventType.TOOL_RESULT, {
                "tool_result": result.to_dict(), "attempt": 1,
            })
            if not result.ok:
                return self._tool_failure(header, playbook, state, step, result)
            output = result.output if isinstance(result.output, Mapping) else {}
            nested = output.get("result") if isinstance(output.get("result"), Mapping) else {}
            raw = output if is_envelope(output) else nested
            view = executor_view(raw) if is_envelope(raw) else dict(nested or output)
            emitted = _ordered_emitted_fact_refs(output, nested, view)
            merged_emitted.extend(emitted)
            last_view = dict(view)
            last_output = dict(output)
            last_nested = nested
            last_result = result
            if step.admit_emitted:
                state.snapshot, state.permission = admit_emitted_fact_refs(
                    snapshot=state.snapshot,
                    permission=state.permission,
                    result=result,
                    expand=None,
                    resolve_record=getattr(self.tools, "resolve_record", None),
                    on_unresolvable=lambda dropped: self._event(
                        header, step.step_id, EventType.ERROR, {
                            "category": "emitted_fact_ref_unresolvable",
                            "rejected_refs": list(dropped),
                            "tool_name": result.tool_name,
                        },
                    ),
                    on_admitted=lambda admitted: self._event(
                        header, step.step_id, EventType.CONTEXT_SNAPSHOT, {
                            "context_snapshot": admitted.to_dict(),
                        },
                    ),
                )
            next_page = view.get("next_page")
            if not step.paginate or next_page is None:
                break
            page = int(next_page)
        last_view["emitted_fact_refs"] = list(dict.fromkeys(merged_emitted))
        record = StepRecord(
            step_id=step.step_id,
            ok=True,
            result=last_view,
            emitted_fact_refs=tuple(dict.fromkeys(merged_emitted)),
            output=last_output,
        )
        state.steps[step.step_id] = record
        apply_bind(step.bind, record, state)
        if step.step_id == "extract" and playbook.on_empty_extract == "stop":
            if _extract_is_empty(record.result):
                return self._answer(
                    header, playbook, step.step_id, StopReason.EVIDENCE_INSUFFICIENT,
                    "extract.axis_grid produced no axis source facts",
                    _citations(state),
                )
        if step.capability_id == "view.object.card":
            state.card = dict(last_nested) if last_nested else dict(last_output)
        del last_result
        return None

    def _tool_failure(
        self,
        header: RequestHeader,
        playbook: Playbook,
        state: PlaybookState,
        step: PlaybookStep,
        result: ToolExecutionResult,
    ) -> PlaybookRunResult | None:
        code = result.error_code or "tool_failed"
        state.steps[step.step_id] = StepRecord(
            step_id=step.step_id, ok=False, error_code=code,
            output=dict(result.output) if isinstance(result.output, Mapping) else {},
        )
        if code in AUTH_STOP_CODES:
            return self._answer(
                header, playbook, step.step_id, StopReason.TOOL_FAILED,
                f"capability {step.capability_id} is outside the permission header",
                _citations(state), draft=state.draft, committed_refs=_committed(state),
            )
        if step.on_error == "continue":
            self._event(header, step.step_id, EventType.ERROR, {
                "category": code,
                "tool_name": step.capability_id,
                "message": f"step {step.step_id} failed; continuing",
            })
            apply_bind(step.bind, state.steps[step.step_id], state)
            return None
        return self._answer(
            header, playbook, step.step_id, StopReason.TOOL_FAILED,
            f"受控工具 {step.capability_id} 执行失败，未产生推测结果。",
            _citations(state), draft=state.draft, committed_refs=_committed(state),
        )

    def _commit_gate(
        self,
        header: RequestHeader,
        playbook: Playbook,
        state: PlaybookState,
    ) -> PlaybookRunResult | None:
        compose = state.steps.get(playbook.commit_after)
        if compose is None or compose.skipped or not compose.ok:
            return None
        assembly = state.assembly
        if assembly is None:
            raw = compose.result.get("assembly_spec")
            if not isinstance(raw, Mapping) and isinstance(compose.result.get("data"), Mapping):
                raw = compose.result["data"].get("assembly_spec")
            if not isinstance(raw, Mapping):
                return self._answer(
                    header, playbook, "validate", StopReason.TOOL_FAILED,
                    "workspace.compose did not return an assembly_spec",
                    _citations(state),
                )
            assembly = ObjectAssemblySpec.from_dict(raw)
            state.assembly = assembly
        try:
            prepared = self.commit_bridge.prepare_assembly(
                header, state.snapshot, assembly, state.permission,
            )
        except Exception as error:
            self._event(header, "validate", EventType.ERROR, {
                "category": "validation_port_failed", "message": str(error),
            })
            return self._answer(
                header, playbook, "validate", StopReason.VALIDATION_FAILED,
                "确定性验证服务执行失败，草案未提交。",
                _citations(state), draft=assembly.to_dict(),
            )
        state.draft = assembly.to_dict()
        self._event(header, "validate", EventType.DRAFT_CREATED, {
            "assembly_spec": json_plain(assembly.to_dict()),
            "citations": list(_citations(state)),
            "draft_ref": _draft_ref(prepared),
        })
        report = prepared.validation
        self._event(header, "validate", EventType.VALIDATION, {
            "validation": report.to_dict(),
        })
        if not report.passed:
            return self._answer(
                header, playbook, "validate", StopReason.VALIDATION_FAILED,
                "草案未通过确定性验证。",
                _citations(state), draft=state.draft,
            )
        try:
            committed = self.commit_bridge.commit_prepared(prepared)
        except Exception as error:
            self._event(header, "commit", EventType.ERROR, {
                "category": "commit_engine_failed", "message": str(error),
            })
            return self._answer(
                header, playbook, "commit", StopReason.HUMAN_REVIEW_REQUIRED,
                "提交服务执行失败，草案未写入正式账本。",
                _citations(state), draft=state.draft,
            )
        accepted = committed.outcome == "accepted" and bool(committed.canonical_ref)
        self._event(header, "commit", EventType.DECISION, {
            "decision_ref": committed.decision_ref,
            "committed": accepted,
            "reason_code": None if accepted else committed.outcome,
            "issue_refs": list(committed.issue_refs),
            "outcome": committed.outcome,
        })
        state.commit_outcome = committed.outcome
        if not accepted:
            return self._answer(
                header, playbook, "commit", StopReason.HUMAN_REVIEW_REQUIRED,
                "Commit Policy 已决定暂缓提交。",
                _citations(state), draft=state.draft,
            )
        state.commit_canonical_ref = committed.canonical_ref
        self._event(header, "commit", EventType.COMMIT, {
            "commit_result": {
                "committed": True,
                "decision_ref": committed.decision_ref,
                "committed_refs": [committed.canonical_ref],
                "issue_refs": list(committed.issue_refs),
                "reason_code": None,
                "canonical_ref": committed.canonical_ref,
            },
        })
        return None

    def _answer(
        self,
        header: RequestHeader,
        playbook: Playbook,
        step_id: str,
        reason: StopReason,
        answer: str,
        citations: tuple[str, ...],
        *,
        draft: Mapping[str, Any] | None = None,
        committed_refs: tuple[str, ...] = (),
        card: Mapping[str, Any] | None = None,
    ) -> PlaybookRunResult:
        self._event(header, step_id, EventType.ANSWER, {
            "stop_reason": reason.value,
            "answer": answer,
            "citations": list(citations),
            "draft_retained": draft is not None,
            "committed_refs": list(committed_refs),
        })
        return PlaybookRunResult(
            session_id=header.session_id,
            playbook_id=playbook.playbook_id,
            stop_reason=reason,
            answer=answer,
            citations=citations,
            draft=draft,
            committed_refs=committed_refs,
            card=card,
        )

    def _event(
        self,
        header: RequestHeader,
        step_id: str,
        event_type: EventType,
        payload: Mapping[str, Any],
    ) -> None:
        self.events.append(
            session_id=header.session_id,
            turn_id=TURN_ID,
            step_id=step_id,
            event_type=event_type,
            payload=payload,
        )


def _playbook_capabilities(stack: SkillStack, playbook: Playbook | None) -> tuple[str, ...]:
    """Intersection plus playbook-step ids granted by a non-constitution skill.

    plan.intake is playbook-authorized and must not enter the constitution LLM list.
    Constitution listing a capability does not by itself authorize a playbook step.
    """

    from cdm_ir.harness.skills import SkillLayer

    allowed = list(stack.allowed_capabilities)
    granted_by_narrow = {
        item
        for spec in stack.specs
        if spec.layer is not SkillLayer.CONSTITUTION
        for item in spec.allowed_capabilities
    }
    if playbook is None:
        return tuple(allowed)
    for step in playbook.steps:
        if step.capability_id in granted_by_narrow and step.capability_id not in allowed:
            allowed.append(step.capability_id)
    return tuple(allowed)


def _empty_snapshot(
    header: RequestHeader, stack: SkillStack, playbook: Playbook | None = None,
) -> tuple[ContextSnapshot, PermissionHeader]:
    required = tuple(sorted({
        value for spec in stack.specs for value in spec.required_evidence
    }))
    validators = tuple(sorted({
        value for spec in stack.specs for value in spec.validators
    }))
    permission = PermissionHeader(
        goal=header.goal,
        scope=header.scope.to_record(),
        skill_ids=stack.skill_ids,
        allowed_capabilities=_playbook_capabilities(stack, playbook),
        allowed_fact_refs=(),
        allowed_expansion_refs=(),
        required_evidence=required,
        required_validators=validators,
    )
    identity = canonical_hash({
        "request_id": header.request_id, "skill_ids": stack.skill_ids, "kind": "deterministic",
    })[:20]
    snapshot = ContextSnapshot(
        snapshot_id=f"context:deterministic:{identity}",
        goal=header.goal,
        scope=header.scope.to_record(),
        skill_ids=stack.skill_ids,
        items=(),
        allowed_fact_refs=(),
        token_budget=8000,
        estimated_tokens=0,
        permission_header=permission.to_dict(),
        satisfied_required_evidence=(),
        missing_required_evidence=required,
    )
    return snapshot, PermissionHeader.from_dict(snapshot.permission_header)


def _playbook_plan(
    header: RequestHeader, playbook: Playbook, permission: PermissionHeader
) -> StructuredPlan:
    steps = tuple(
        PlanStep(
            step_id=step.step_id,
            stage="ACT",
            objective=step.capability_id,
            allowed_capabilities=(step.capability_id,),
        )
        for step in playbook.steps
    )
    return StructuredPlan(
        plan_id=f"playbook:{playbook.playbook_id}@{playbook.version}",
        goal=header.goal,
        steps=steps,
        permission_header_hash=permission.header_hash,
        closed_policy={
            "allowed_capabilities": list(permission.allowed_capabilities),
            "allowed_fact_refs": list(permission.allowed_fact_refs),
            "allowed_expansion_refs": list(permission.allowed_expansion_refs),
            "required_evidence": list(permission.required_evidence),
            "required_validators": list(permission.required_validators),
            "scope": header.scope.to_record(),
            "playbook_id": playbook.playbook_id,
            "session_kind": "deterministic",
        },
    )


def _ordered_emitted_fact_refs(
    output: Mapping[str, Any],
    nested: Mapping[str, Any],
    view: Mapping[str, Any] | None = None,
) -> tuple[str, ...]:
    admitted = extract_emitted_fact_refs(output)
    if admitted:
        return admitted
    admitted = extract_emitted_fact_refs(nested)
    if admitted:
        return admitted
    if isinstance(view, Mapping):
        admitted = extract_emitted_fact_refs(view)
        if admitted:
            return admitted
    raw = (view or {}).get("emitted_fact_refs") if view else None
    if raw is None:
        raw = nested.get("emitted_fact_refs")
    if raw is None:
        raw = output.get("emitted_fact_refs")
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(item for item in raw if isinstance(item, str) and item.strip())


def _extract_is_empty(result: Mapping[str, Any]) -> bool:
    if result.get("status") == "empty":
        return True
    labels = result.get("labels") or ()
    count = int(result.get("count") or 0)
    warnings = result.get("warnings") or ()
    return (not labels) or count == 0 or "no_axis_source_facts" in warnings


def _citations(state: PlaybookState) -> tuple[str, ...]:
    allowed = set(state.snapshot.allowed_fact_refs)
    refs: list[str] = []
    if state.assembly is not None:
        for assertion in state.assembly.properties:
            refs.extend(assertion.evidence_refs)
    return tuple(ref for ref in refs if ref in allowed)


def _committed(state: PlaybookState) -> tuple[str, ...]:
    if state.commit_canonical_ref:
        return (state.commit_canonical_ref,)
    return ()


def _draft_ref(prepared: Any) -> str | None:
    draft = getattr(prepared, "draft", None)
    if draft is None:
        return None
    raw = draft.to_record() if hasattr(draft, "to_record") else None
    if isinstance(raw, Mapping):
        return str(raw.get("record_id") or "") or None
    return None
