"""WP0-2: AssistRunner statuses, both task styles, budget, concurrency, cache, audit, replay,
switches, registry, vision self-check and the LLMProvider adapter. No test touches the network."""

from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from cdm_ir.llm import settings as llm_settings
from cdm_ir.llm.assist import (
    AssistAuditLog,
    AssistBudget,
    AssistCallContext,
    AssistCandidates,
    AssistConfig,
    AssistEvidence,
    AssistHarnessError,
    AssistImage,
    AssistItemResult,
    AssistOption,
    AssistProviderError,
    AssistRegistry,
    AssistRequest,
    AssistRequestError,
    AssistRunner,
    AssistStatus,
    CheckName,
    Checks,
    ClosedChoiceTask,
    ExpectedItem,
    LLMProviderAdapter,
    OutcomeReason,
    ProjectAssistSettings,
    ProviderErrorKind,
    ProviderReply,
    ReasonCode,
    RecordingProvider,
    ReplayMiss,
    ReplayProvider,
    SchemaTask,
    ScriptExhausted,
    ScriptedProvider,
    SessionQuota,
    SessionQuotaBook,
    VisionSelfCheck,
    check_axis_range,
    check_closed_ids,
    check_enum,
    check_number_verbatim,
    check_pattern,
    classify_provider_error,
    is_offline_provider,
    find_duplicates,
    prompt_frame_hash,
    read_project_assist_block,
    replay_provider,
    requests_abandoned,
    requests_in_flight,
    resolve_assist_config,
    resolve_refs,
    sample_path,
    scrub_secrets,
)
from cdm_ir.llm.assist.budget import LEVEL_BUDGETS, BudgetTracker, level_budget
from cdm_ir.llm.assist.runner import (
    VERIFY_MIN_S,
    VISION_PROBE_CALL_S,
    VISION_PROBE_TASK_ID,
    VISION_RETRY_AFTER_S,
    _SafeClock,
    backend_image_preparation,
    backend_request_identity,
    render_digits_png,
    thinking_slots,
)
from cdm_ir.llm.backends import openai_http
from cdm_ir.llm.backends.openai_http import HttpBackendError
from cdm_ir.llm.cache import LLMCache
from cdm_ir.llm.errors import LLMProviderError
from cdm_ir.llm.provider import LLMResponse


FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "assist_replay" / "core"


def on(**overrides: Any) -> AssistConfig:
    """Assist switched on globally and for the project (assist is per-project opt-in)."""

    project = overrides.pop("project", ProjectAssistSettings(enabled=True))
    return AssistConfig(assist_enabled=True, project=project, **overrides)


ON = on()
VISION_ON = on(project=ProjectAssistSettings(enabled=True, vision=True))


class LiveScriptedProvider(ScriptedProvider):
    """A scripted provider with its own ``complete``: the runner treats it as a live model."""

    def complete(self, request: AssistRequest) -> ProviderReply:
        return super().complete(request)


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def wait_until(predicate, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


class AssistTestCase(unittest.TestCase):
    """Every test leaves no assist request in flight: abandoned calls must return."""

    def tearDown(self) -> None:
        self.assertTrue(wait_until(lambda: requests_in_flight() == 0), "assist requests still in flight")


class StingyQuota:
    """A session hook that admits requests but grants no reservation of ``min_seconds`` > 0.05."""

    def __init__(self) -> None:
        self.reserved: list[tuple[float, float]] = []

    def admit_request(self) -> bool:
        return True

    def remaining_seconds(self) -> float:
        return 100.0

    def charge(self, seconds: float) -> None:
        pass

    def reserve(self, seconds: float, *, min_seconds: float = 0.0) -> float | None:
        self.reserved.append((float(seconds), float(min_seconds)))
        return None if min_seconds > 0.05 else min(seconds, 0.05)

    def settle(self, granted: float, used: float) -> None:
        pass


# ---------------------------------------------------------------------------
# Style 2: closed-choice task (shared case shape, schema and V2–V9)
# ---------------------------------------------------------------------------


def resolve_task(**overrides: Any) -> ClosedChoiceTask:
    params: dict[str, Any] = {"task_label": "候选消歧", "enabled_by_default": True, "thinking": "off"}
    params.update(overrides)
    return ClosedChoiceTask(
        params.pop("task_id", "drawing.candidate_resolve"),
        params.pop("prompt_version", "dcr-test-1"),
        "判断抗渗等级的取值位置；只能引用给出的证据。",
        **params,
    )


def make_cases(task: ClosedChoiceTask, count: int = 2) -> list:
    return [
        task.make_case(
            f"c{index}",
            f"ground:fact-{index}@1",
            "抗渗等级的取值在哪里？",
            [
                AssistOption("o1", "取值在同一行", "verbatim"),
                AssistOption("o2", "与本构件无关"),
                AssistOption("o3", "抗渗", "label_in_evidence"),
            ],
            [
                AssistEvidence("e1", f"cad:84194:{index:X}A1", f"KZ{index} 抗渗等级P8", "same_line"),
                AssistEvidence("e2", f"cad:84194:{index:X}A2", "混凝土强度等级C30", "next_line"),
            ],
            value_pattern=r"P(6|8|10|12)",
        )
        for index in range(1, count + 1)
    ]


def prompt_input(request: AssistRequest) -> dict:
    return json.loads(request.prompt.split("\n", 1)[1])


def prompt_case_ids(request: AssistRequest) -> list[str]:
    return [case["case_id"] for case in prompt_input(request)["candidates"]["cases"]]


def good(case_id: str) -> dict:
    return {"case_id": case_id, "option_id": "o1", "evidence_ids": ["e1"], "value_text": "P8", "value_from": "e1"}


def accept_all(request: AssistRequest) -> dict:
    return {"task": request.task_id, "decisions": [good(case_id) for case_id in prompt_case_ids(request)]}


def states(outcome) -> list[tuple[str, str, str | None]]:
    return [(item.item_id, str(item.state), item.drop_reason) for item in outcome.items]


def base_key(runner: AssistRunner, task: Any, candidates: Any) -> str:
    """Cache key of the first request ``runner`` would send (request hash without "sha256:")."""

    return runner.preview(task, candidates)[0].request_hash.split(":", 1)[1]


# ---------------------------------------------------------------------------
# Style 1: task-supplied schema, shaped like A1 (column/slab §5.1)
# ---------------------------------------------------------------------------

ELEVATION_PATTERN = r"-?\d+\.\d{3}"
LEVEL_ALIAS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["groups"],
    "properties": {
        "groups": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["mention_ids", "bindings"],
                "properties": {
                    "mention_ids": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                    "bindings": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["literal_id", "value_text"],
                            "properties": {
                                "literal_id": {"type": "string"},
                                "value_text": {"type": "string"},
                                "axis_from": {"type": ["string", "null"]},
                                "axis_to": {"type": ["string", "null"]},
                            },
                        },
                    },
                },
            },
        }
    },
}


class LevelAliasTask(SchemaTask):
    """Groups level names and binds each group to verbatim elevations; only primitives are used."""

    task_id = "structure.level_alias"
    prompt_version = "la-test-1"
    thinking = "off"
    task_label = "标高名称归并"
    instructions = "哪些标高名称指同一层；每一组对应哪一句里的哪个数字；该数字有没有轴线范围限定。只引用给出的 id。"
    answer_schema = LEVEL_ALIAS_SCHEMA
    answer_example = {
        "groups": [
            {"mention_ids": ["m1", "m2"], "bindings": [{"literal_id": "l1", "value_text": "22.500", "axis_from": None, "axis_to": None}]}
        ]
    }
    enabled_by_default = True

    def verify(self, answer, candidates):
        mentions = {item["id"]: item for item in candidates.view["mentions"]}
        literals = {item["id"]: item for item in candidates.view["literals"]}
        axes = candidates.context["axes"]
        groups = answer["groups"]
        repeated = find_duplicates(mention for group in groups for mention in group["mention_ids"])
        items = []
        for group_index, group in enumerate(groups, start=1):
            group_id = f"g{group_index}"
            checks = Checks(group_id)
            checks.run(CheckName.CLOSED_IDS, check_closed_ids(group["mention_ids"], mentions))
            checks.run(
                CheckName.UNIQUE,
                ReasonCode.DUPLICATE_ID if repeated & set(group["mention_ids"]) else None,
            )
            if not checks.ok:
                items.append(checks.result())
                continue
            items.append(
                checks.result(
                    payload={"names": [mentions[mention]["text"] for mention in group["mention_ids"]]},
                    evidence_refs=resolve_refs(group["mention_ids"], candidates.refs),
                )
            )
            bindings = []
            for binding_index, binding in enumerate(group["bindings"], start=1):
                binding_checks = Checks(f"{group_id}.b{binding_index}")
                literal = literals.get(binding["literal_id"])
                texts = [literal["text"]] if literal else []
                axis_from, axis_to = binding.get("axis_from"), binding.get("axis_to")
                (
                    binding_checks.run(CheckName.CLOSED_IDS, check_closed_ids([binding["literal_id"]], literals))
                    and binding_checks.run(CheckName.VERBATIM, check_number_verbatim(binding["value_text"], texts))
                    and binding_checks.run(CheckName.VALUE_PATTERN, check_pattern(binding["value_text"], ELEVATION_PATTERN))
                    and (
                        (axis_from is None and axis_to is None)
                        or (
                            binding_checks.run(CheckName.AXIS_LABEL, check_axis_range(axis_from, axis_to, texts))
                            and all(binding_checks.run(CheckName.ENUM, check_enum(axis, axes)) for axis in (axis_from, axis_to))
                        )
                    )
                )
                bindings.append((binding_checks, binding))
            values_by_range: dict[tuple, set[str]] = {}
            for binding_checks, binding in bindings:
                if binding_checks.ok:
                    key = (binding.get("axis_from"), binding.get("axis_to"))
                    values_by_range.setdefault(key, set()).add(binding["value_text"])
            for binding_checks, binding in bindings:
                key = (binding.get("axis_from"), binding.get("axis_to"))
                binding_checks.run(
                    CheckName.UNIQUE, ReasonCode.CONFLICT if len(values_by_range.get(key, ())) > 1 else None
                )
                ok = binding_checks.ok
                items.append(
                    binding_checks.result(
                        payload={"group": group_id, "value_text": binding["value_text"], "axis_from": key[0], "axis_to": key[1]},
                        evidence_refs=[candidates.refs[binding["literal_id"]]] if ok else (),
                    )
                )
        return items


def level_candidates(axes=("1", "2", "9", "10")) -> AssistCandidates:
    return AssistCandidates(
        view={
            "mentions": [
                {"id": "m1", "text": "主屋面", "drawing_id": "84194", "kind": "title"},
                {"id": "m2", "text": "屋面层", "drawing_id": "84195", "kind": "schedule_range"},
                {"id": "m3", "text": "楼梯屋面", "drawing_id": "84196", "kind": "schedule_range"},
                {"id": "m4", "text": "电梯屋面", "drawing_id": "84196", "kind": "note"},
            ],
            "literals": [
                {"id": "l1", "text": "主屋面结构标高22.500", "drawing_id": "84194"},
                {"id": "l2", "text": "1-2轴楼梯电梯屋面为建筑找坡标高26.200", "drawing_id": "84196"},
                {"id": "l3", "text": "9-10轴楼梯电梯楼面结构标高28.250", "drawing_id": "84196"},
                {"id": "l4", "text": "1-2轴屋面结构标高25.900", "drawing_id": "84196"},
            ],
        },
        refs={
            "m1": "cad:84194:1A2B",
            "m2": "cad:84195:2B3C",
            "m3": "cad:84196:3C4D",
            "m4": "cad:84196:4D5E",
            "l1": "cad:84194:5E6F",
            "l2": "cad:84196:6F70",
            "l3": "cad:84196:7081",
            "l4": "cad:84196:8192",
        },
        context={"axes": list(axes)},
    )


LEVEL_ANSWER = {
    "groups": [
        {"mention_ids": ["m1", "m2"], "bindings": [{"literal_id": "l1", "value_text": "22.500", "axis_from": None, "axis_to": None}]},
        {
            "mention_ids": ["m3", "m4"],
            "bindings": [
                {"literal_id": "l2", "value_text": "26.200", "axis_from": "1", "axis_to": "2"},
                {"literal_id": "l2", "value_text": "26.000", "axis_from": "9", "axis_to": "10"},
                {"literal_id": "l9", "value_text": "28.250", "axis_from": "9", "axis_to": "10"},
                {"literal_id": "l3", "value_text": "28.250", "axis_from": "9", "axis_to": "11"},
            ],
        },
        {"mention_ids": ["m5"], "bindings": []},
    ]
}


# ---------------------------------------------------------------------------
# A permissive task that leaves every check to the runner
# ---------------------------------------------------------------------------


class EchoTask(SchemaTask):
    """Accepts the mentions the model lists; the schema allows any object."""

    task_id = "structure.echo"
    prompt_version = "echo-test-1"
    thinking = "off"
    instructions = "列出要采纳的 mention id。"
    answer_schema = {"type": "object"}
    enabled_by_default = True

    def expected_items(self, candidates):
        return [ExpectedItem(mention["id"]) for mention in candidates.view["mentions"]]

    def verify(self, answer, candidates):
        return [
            AssistItemResult.accepted(item_id, {"text": item_id}, [candidates.refs[item_id]])
            for item_id in answer.get("accept", [])
            if item_id in candidates.refs
        ]


def echo_candidates(count: int = 3) -> AssistCandidates:
    return AssistCandidates(
        {"mentions": [{"id": f"m{index}", "text": f"名称{index}"} for index in range(1, count + 1)]},
        {f"m{index}": f"cad:84194:{index}F{index}" for index in range(1, count + 1)},
    )


# ---------------------------------------------------------------------------
# Replay fixture (tests/fixtures/assist_replay/core/), recorded once with a scripted provider
# ---------------------------------------------------------------------------

REPLAY_ANSWER = {
    "task": "drawing.candidate_resolve",
    "decisions": [
        {"case_id": "c1", "option_id": "o1", "evidence_ids": ["e1"], "value_text": "P8", "value_from": "e1"},
        {"case_id": "c2", "option_id": "unknown", "evidence_ids": [], "value_text": None, "value_from": None},
        {"case_id": "c3", "option_id": "o1", "evidence_ids": ["e1"], "value_text": "P10", "value_from": "e1"},
    ],
}


def replay_fixture_case():
    task = ClosedChoiceTask(
        "drawing.candidate_resolve",
        "dcr-replay-1",
        "判断抗渗等级的取值位置；只能引用给出的证据。",
        task_label="候选消歧",
        enabled_by_default=True,
        thinking="off",
    )
    cases = [
        task.make_case(
            f"c{index}",
            f"ground:replay-{index}@1",
            "抗渗等级的取值在哪里？",
            [AssistOption("o1", "取值在同一行", "verbatim"), AssistOption("o2", "与本构件无关")],
            [AssistEvidence("e1", f"cad:90001:{index}F", f"WKL{index} 抗渗等级P8", "same_line")],
            value_pattern=r"P(6|8|10|12)",
        )
        for index in range(1, 4)
    ]
    return task, cases


HOSTILE_HTTP_ENVIRONMENTS = (
    {"CDM_IR_LLM_HTTP_MAX_TOKENS": "8192", "CDM_IR_LLM_HTTP_THINKING": "high"},
    {"CDM_IR_LLM_HTTP_THINKING": "max", "CDM_IR_LLM_HTTP_TIMEOUT_S": "5"},
    {"CDM_IR_LLM_HTTP_THINKING": "bogus"},
)


def deepseek_identity(
    *, task_id: str, thinking: str, max_tokens: int, images: bool, prompt_version: str | None = None
) -> dict[str, Any] | None:
    """The DeepSeek backend's identity of one request, as ``LLMProviderAdapter`` gives it."""

    return backend_request_identity("deepseek", thinking=thinking, max_tokens=max_tokens, images=images)


def record_core_fixture() -> Path:
    """Re-record the core replay sample (after a prompt, rules, envelope or wire change)."""

    task, cases = replay_fixture_case()
    for old in (FIXTURE_DIR / task.task_id).glob("*.json"):
        old.unlink()
    provider = RecordingProvider(
        ScriptedProvider([REPLAY_ANSWER], model="deepseek-flash", backend="deepseek", identity=deepseek_identity),
        FIXTURE_DIR,
        note="synthetic WP0-2 core sample written by a scripted provider; no model was called",
    )
    AssistRunner(provider, config=ON).run(task, cases)
    [request] = provider.inner.calls
    return sample_path(FIXTURE_DIR, task.task_id, request.request_hash)


# ---------------------------------------------------------------------------
# Fake LLMProvider (WP0-1 interface) for the adapter
# ---------------------------------------------------------------------------


class FakeLLMProvider:
    backend = "deepseek"
    model = "deepseek-flash"
    reasoning_effort = "none"

    def __init__(self, results: list[Any]) -> None:
        self.results = list(results)
        self.calls: list[dict[str, Any]] = []

    def complete(
        self, prompt, *, output_schema=None, sample_index=None, images=(), timeout_s=None, thinking=None, max_tokens=None
    ):
        self.calls.append(
            {
                "prompt": prompt,
                "output_schema": output_schema,
                "sample_index": sample_index,
                "images": list(images),
                "timeout_s": timeout_s,
                "thinking": thinking,
                "max_tokens": max_tokens,
            }
        )
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        if callable(result):
            result = result(prompt)
        return result


def llm_response(text: str, **overrides: Any) -> LLMResponse:
    fields: dict[str, Any] = {
        "text": text,
        "data": json.loads(text),
        "model": "deepseek-flash",
        "reasoning_effort": "none",
        "cache_hit": False,
        "backend": "deepseek",
        "usage": {"prompt_tokens": 900, "completion_tokens": 120},
        "finish_reason": "stop",
        "latency_ms": 1300,
    }
    fields.update(overrides)
    return LLMResponse(**fields)


def answer_prompt(prompt: str) -> LLMResponse:
    view = json.loads(prompt.split("\n", 1)[1])
    ids = [case["case_id"] for case in view["candidates"]["cases"]]
    return llm_response(json.dumps({"task": view["task"], "decisions": [good(case_id) for case_id in ids]}))


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class StatusTests(AssistTestCase):
    """One test per §3.7 status; assist failures never raise into the caller."""

    def test_status_completed(self) -> None:
        task = resolve_task()
        cases = make_cases(task, 2)
        provider = ScriptedProvider(accept_all)
        outcome = AssistRunner(provider, config=ON).run(task, cases, AssistBudget(timeout_s=20, max_calls=1))
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertEqual(states(outcome), [("c1", "accepted", None), ("c2", "accepted", None)])
        self.assertEqual(outcome.items[0].evidence_refs, ("cad:84194:1A1",))
        self.assertEqual(outcome.items[0].call_ref, outcome.meta["call_ref"])
        self.assertTrue(outcome.meta["call_ref"].startswith("assist-call:"))
        self.assertTrue(outcome.meta["prompt_hash"].startswith("sha256:"))
        self.assertEqual(outcome.meta["prompt_hash"], prompt_frame_hash(task))
        self.assertEqual((outcome.meta["model"], outcome.meta["cache_hit"], outcome.meta["calls"]), ("scripted-model", False, 1))
        self.assertEqual(outcome.meta["rules_version"], "ccr-4")
        self.assertEqual(
            outcome.validator_refs(outcome.items[0])[:2],
            ("assist:drawing.candidate_resolve@dcr-test-1", "assist-rules:ccr-4"),
        )
        [request] = provider.calls
        self.assertEqual(request.sample_index, 0)
        self.assertLessEqual(request.timeout_s, 20.0)
        self.assertNotIn("cad:", request.prompt)
        self.assertNotIn("ground:", request.prompt)
        self.assertEqual(outcome.summary()["counts"], {"requested": 2, "accepted": 2, "abstained": 0, "dropped": 0, "not_attempted": 0, "unverifiable": 0})

    def test_status_partial(self) -> None:
        task = resolve_task(max_cases_per_call=1)
        provider = ScriptedProvider(accept_all)
        outcome = AssistRunner(provider, config=ON).run(task, make_cases(task, 3), AssistBudget(max_calls=2))
        self.assertEqual(outcome.status, AssistStatus.PARTIAL)
        self.assertEqual(
            states(outcome),
            [("c1", "accepted", None), ("c2", "accepted", None), ("c3", "not_attempted", "budget_exhausted")],
        )
        self.assertEqual(outcome.meta["reason"], "max_calls")
        self.assertEqual(len(provider.calls), 2)
        self.assertEqual(outcome.standard_llm_meta()["status"], "completed")

    def test_status_disabled(self) -> None:
        task = resolve_task()
        provider = ScriptedProvider(accept_all)
        outcome = AssistRunner(provider, config=AssistConfig()).run(task, make_cases(task))
        self.assertEqual((outcome.status, outcome.meta["reason"], outcome.items), (AssistStatus.DISABLED, "assist_off", ()))
        self.assertEqual(provider.calls, [])
        self.assertEqual(outcome.standard_llm_meta()["status"], "not_requested")

    def test_status_unavailable(self) -> None:
        task = resolve_task()
        cases = make_cases(task)
        no_provider = AssistRunner(None, config=ON).run(task, cases)
        self.assertEqual((no_provider.status, no_provider.meta["reason"]), (AssistStatus.UNAVAILABLE, "no_provider"))
        not_ready = ScriptedProvider(accept_all)
        not_ready.available = lambda: False
        outcome = AssistRunner(not_ready, config=ON).run(task, cases)
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.UNAVAILABLE, "provider_not_ready"))
        self.assertEqual(not_ready.calls, [])
        for error in (
            RuntimeError("boom"),
            KeyError("choices"),
            OSError("socket closed"),
            AssertionError("backend invariant"),
            AssistProviderError("unavailable", "no key"),
        ):
            with self.subTest(error=type(error).__name__):
                outcome = AssistRunner(ScriptedProvider([error]), config=ON).run(task, cases)
                self.assertEqual((outcome.status, outcome.items), (AssistStatus.UNAVAILABLE, ()))
                self.assertTrue(outcome.meta["errors"])

    def test_status_timeout(self) -> None:
        task = resolve_task()
        outcome = AssistRunner(
            ScriptedProvider([AssistProviderError("timeout", "read timed out")]), config=ON
        ).run(task, make_cases(task))
        self.assertEqual((outcome.status, outcome.meta["reason"], outcome.items), (AssistStatus.TIMEOUT, "call_timeout", ()))
        self.assertEqual(outcome.standard_llm_meta()["status"], "provider_unavailable")

    def test_status_budget_exhausted(self) -> None:
        task = resolve_task()
        cases = make_cases(task)
        provider = ScriptedProvider(accept_all)
        runner = AssistRunner(provider, config=ON)
        no_calls = runner.run(task, cases, AssistBudget(max_calls=0))
        self.assertEqual((no_calls.status, no_calls.meta["reason"]), (AssistStatus.BUDGET_EXHAUSTED, "max_calls"))
        no_time = runner.run(task, cases, AssistBudget(timeout_s=1.0, min_call_s=2.0))
        self.assertEqual((no_time.status, no_time.meta["reason"]), (AssistStatus.BUDGET_EXHAUSTED, "deadline"))
        quota = SessionQuota(max_tool_calls=1)
        self.assertTrue(quota.begin_tool_call())
        self.assertFalse(quota.begin_tool_call())
        no_quota = runner.run(task, cases, AssistBudget(session=quota))
        self.assertEqual((no_quota.status, no_quota.meta["reason"]), (AssistStatus.BUDGET_EXHAUSTED, "session_quota"))
        self.assertEqual(provider.calls, [])

    def test_status_invalid_output(self) -> None:
        task = resolve_task()
        cases = make_cases(task)
        for text, reason in (
            ("not json", "invalid_json"),
            ("", "empty_response"),
            ('```json\n{"task": "x", "decisions": []}\n```', "invalid_json"),
            (json.dumps({"task": "x", "decisions": [{"case_id": "c1"}]}), "schema_mismatch"),
            (json.dumps({"decisions": []}), "schema_mismatch"),
            (json.dumps({"task": "plan.image_transcribe", "decisions": [good("c1")]}), "task_mismatch"),
        ):
            with self.subTest(reason=reason, text=text[:20]):
                outcome = AssistRunner(ScriptedProvider([text]), config=ON).run(task, cases)
                self.assertEqual((outcome.status, outcome.meta["reason"], outcome.items), (AssistStatus.INVALID_OUTPUT, reason, ()))

    def test_any_finish_reason_but_stop_is_incomplete(self) -> None:
        task = resolve_task()
        for finish_reason in ("content_filter", "tool_calls", "insufficient_system_resource"):
            with self.subTest(finish_reason=finish_reason):
                reply = ProviderReply(json.dumps({"task": task.task_id, "decisions": [good("c1")]}), finish_reason=finish_reason)
                outcome = AssistRunner(ScriptedProvider([reply]), config=ON).run(task, make_cases(task))
                self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.INVALID_OUTPUT, "incomplete_response"))


class TaskStyleTests(AssistTestCase):
    def test_closed_choice_task_drops_adversarial_decisions_item_by_item(self) -> None:
        task = resolve_task()
        cases = make_cases(task, 7)
        answer = {
            "task": task.task_id,
            "decisions": [
                good("c1"),
                {**good("c2"), "option_id": "o9"},
                {**good("c3"), "value_text": "P10"},
                {**good("c4"), "value_text": "KZ4 抗渗等级P8"},
                good("c5"),
                good("c5"),
                {**good("c6"), "evidence_ids": ["e1", "e9"]},
                {"case_id": "c7", "option_id": "o3", "evidence_ids": ["e2"], "value_text": None, "value_from": None},
                good("c99"),
            ],
        }
        outcome = AssistRunner(ScriptedProvider([answer]), config=ON).run(task, cases)
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertEqual(
            states(outcome),
            [
                ("c1", "accepted", None),
                ("c2", "dropped", "option_not_in_closed_set"),
                ("c3", "dropped", "value_not_verbatim"),
                ("c4", "dropped", "value_pattern_mismatch"),
                ("c5", "dropped", "duplicate_case"),
                ("c6", "dropped", "evidence_not_in_closed_set"),
                ("c7", "dropped", "label_not_in_evidence"),
                ("stray:1:1", "dropped", "unknown_case"),
            ],
        )
        self.assertEqual(outcome.summary()["counts"]["requested"], 7)
        self.assertEqual(outcome.summary()["dropped_reasons"]["duplicate_case"], 1)

    def test_schema_task_end_to_end(self) -> None:
        task = LevelAliasTask()
        provider = ScriptedProvider([LEVEL_ANSWER])
        outcome = AssistRunner(provider, config=ON).run(task, level_candidates())
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertEqual(
            states(outcome),
            [
                ("g1", "accepted", None),
                ("g1.b1", "accepted", None),
                ("g2", "accepted", None),
                ("g2.b1", "accepted", None),
                ("g2.b2", "dropped", "value_not_verbatim"),
                ("g2.b3", "dropped", "unknown_id"),
                ("g2.b4", "dropped", "axis_not_in_evidence"),
                ("g3", "dropped", "unknown_id"),
            ],
        )
        by_id = {item.item_id: item for item in outcome.items}
        self.assertEqual(by_id["g1"].evidence_refs, ("cad:84194:1A2B", "cad:84195:2B3C"))
        self.assertEqual(by_id["g1"].payload, {"names": ["主屋面", "屋面层"]})
        self.assertEqual(by_id["g2.b1"].evidence_refs, ("cad:84196:6F70",))
        self.assertEqual(by_id["g2.b1"].payload["value_text"], "26.200")
        self.assertIsNone(outcome.meta["rules_version"])
        sent = prompt_input(provider.calls[0])
        self.assertEqual(sent["candidates"], level_candidates().view)
        self.assertIn("output_example", sent)
        self.assertNotIn("axes", json.dumps(sent, ensure_ascii=False))
        self.assertNotIn("cad:", provider.calls[0].prompt)

    def test_level_bindings_from_real_schedule_text(self) -> None:
        # Real A1 strings: a range end, a sign after another CJK word or 至标高 is
        # never bound; only "楼梯屋面结构标高2.500" gives a value.
        texts = {
            "l1": "基础顶面 - (-0.050)",
            "l2": "基础顶面至标高-0.050m处地下水",
            "l3": "基础顶面至标高7.750m柱平面定位",
            "l4": "基础顶-8.400",
            "l5": "楼梯屋面-22.450",
            "l6": "22.500m~23.000m",
            "l7": "楼梯屋面结构标高2.500",
            "l8": "详图-1",
        }
        candidates = AssistCandidates(
            view={
                "mentions": [
                    {"id": "m1", "text": "基础顶面", "drawing_id": "84196", "kind": "schedule_range"},
                    {"id": "m2", "text": "楼梯屋面", "drawing_id": "84196", "kind": "schedule_range"},
                ],
                "literals": [{"id": key, "text": text, "drawing_id": "84196"} for key, text in texts.items()],
            },
            refs={
                "m1": "cad:84196:1A",
                "m2": "cad:84196:2B",
                **{key: f"cad:84196:{index}C" for index, key in enumerate(texts, start=1)},
            },
            context={"axes": ["1", "2"]},
        )

        def bind(literal_id: str, value: str) -> dict:
            return {"literal_id": literal_id, "value_text": value, "axis_from": None, "axis_to": None}

        answer = {
            "groups": [
                {
                    "mention_ids": ["m1"],
                    "bindings": [
                        bind("l1", "-0.050"), bind("l1", "0.050"), bind("l2", "-0.050"), bind("l2", "0.050"),
                        bind("l3", "7.750"), bind("l4", "-8.400"), bind("l4", "8.400"),
                    ],
                },
                {
                    "mention_ids": ["m2"],
                    "bindings": [
                        bind("l5", "-22.450"), bind("l5", "22.450"), bind("l6", "22.500"), bind("l7", "2.500"),
                        bind("l8", "-1"),
                    ],
                },
            ]
        }
        outcome = AssistRunner(ScriptedProvider([answer]), config=ON).run(LevelAliasTask(), candidates)
        bound = [(item.item_id, item.payload["value_text"]) for item in outcome.accepted if "value_text" in item.payload]
        self.assertEqual(bound, [("g2.b4", "2.500")])
        dropped = [reason for _, state, reason in states(outcome) if state == "dropped"]
        self.assertEqual(dropped, ["value_not_verbatim"] * 11)

    def test_axis_bindings_need_an_axis_written_in_the_sentence(self) -> None:
        candidates = AssistCandidates(
            view={
                "mentions": [{"id": "m1", "text": "楼梯屋面", "drawing_id": "84196", "kind": "schedule_range"}],
                "literals": [
                    {"id": "l1", "text": "楼梯屋面结构标高2.500", "drawing_id": "84196"},
                    {"id": "l2", "text": "A-C轴楼梯屋面标高26.200", "drawing_id": "84196"},
                ],
            },
            refs={"m1": "cad:84196:3C4D", "l1": "cad:84196:6F70", "l2": "cad:84196:7081"},
            context={"axes": ["1", "2", "3", "A", "B", "C"]},
        )
        answer = {
            "groups": [
                {
                    "mention_ids": ["m1"],
                    "bindings": [
                        {"literal_id": "l1", "value_text": "2.500", "axis_from": "2", "axis_to": "2"},
                        {"literal_id": "l2", "value_text": "26.200", "axis_from": "A", "axis_to": "C"},
                    ],
                }
            ]
        }
        outcome = AssistRunner(ScriptedProvider([answer]), config=ON).run(LevelAliasTask(), candidates)
        self.assertEqual(
            states(outcome),
            [("g1", "accepted", None), ("g1.b1", "dropped", "axis_not_in_evidence"), ("g1.b2", "accepted", None)],
        )
        self.assertEqual(outcome.items[2].payload, {"group": "g1", "value_text": "26.200", "axis_from": "A", "axis_to": "C"})

    def test_schema_task_conflict_adopts_neither_value(self) -> None:
        answer = {
            "groups": [
                {
                    "mention_ids": ["m3"],
                    "bindings": [
                        {"literal_id": "l2", "value_text": "26.200", "axis_from": "1", "axis_to": "2"},
                        {"literal_id": "l4", "value_text": "25.900", "axis_from": "1", "axis_to": "2"},
                    ],
                }
            ]
        }
        outcome = AssistRunner(ScriptedProvider([answer]), config=ON).run(LevelAliasTask(), level_candidates())
        self.assertEqual(states(outcome), [("g1", "accepted", None), ("g1.b1", "dropped", "conflict"), ("g1.b2", "dropped", "conflict")])

    def test_expected_items_without_an_answer_abstain(self) -> None:
        outcome = AssistRunner(ScriptedProvider([{"accept": ["m2"]}]), config=ON).run(EchoTask(), echo_candidates(3))
        self.assertEqual(
            states(outcome),
            [("m2", "accepted", None), ("m1", "abstained", "no_decision"), ("m3", "abstained", "no_decision")],
        )
        self.assertEqual(outcome.summary()["counts"]["requested"], 3)

    def test_stray_decisions_cannot_collide_with_other_batches(self) -> None:
        task = resolve_task(max_cases_per_call=1)

        def both(request: AssistRequest) -> dict:
            if prompt_case_ids(request) == ["c1"]:
                return {"task": task.task_id, "decisions": [good("c1"), good("c2")]}
            return accept_all(request)

        outcome = AssistRunner(ScriptedProvider(both), config=ON).run(task, make_cases(task, 2), AssistBudget(max_calls=2, max_concurrency=1))
        self.assertEqual(states(outcome), [("c1", "accepted", None), ("stray:1:1", "dropped", "unknown_case"), ("c2", "accepted", None)])
        self.assertEqual(len({item.item_id for item in outcome.items}), len(outcome.items))

    def test_accepted_items_must_cite_candidate_refs(self) -> None:
        def task_returning(refs):
            class Citing(EchoTask):
                def verify(self, answer, candidates):
                    return [AssistItemResult.accepted("m1", {}, refs)]

            return Citing()

        for name, refs in {
            "alias instead of ref": ["m1"],
            "no evidence": [],
            "ref outside the candidates": ["cad:99999:FFFF"],
            "one ref outside": ["cad:84194:1F1", "cad:84194:FFFF"],
        }.items():
            with self.subTest(name):
                outcome = AssistRunner(ScriptedProvider([{"accept": []}]), config=ON).run(task_returning(refs), echo_candidates(1))
                self.assertEqual(states(outcome), [("m1", "dropped", "evidence_not_in_closed_set")])
                self.assertIn("without evidence from the candidates", outcome.meta["errors"][0])
        valid = AssistRunner(ScriptedProvider([{"accept": []}]), config=ON).run(task_returning(["cad:84194:1F1"]), echo_candidates(1))
        self.assertEqual(states(valid), [("m1", "accepted", None)])

    def test_item_ids_are_unique(self) -> None:
        class Twice(EchoTask):
            def verify(self, answer, candidates):
                first = AssistItemResult.accepted("m1", {"n": 1}, [candidates.refs["m1"]])
                return [first, first, AssistItemResult.accepted("m2", {}, [candidates.refs["m2"]])]

        outcome = AssistRunner(ScriptedProvider([{}]), config=ON).run(Twice(), echo_candidates(2))
        self.assertEqual(states(outcome), [("m1", "dropped", "duplicate_id"), ("m2", "accepted", None)])
        self.assertTrue(any("duplicate item ids" in error for error in outcome.meta["errors"]))

    def test_budget_may_be_given_as_mapping(self) -> None:
        task = resolve_task()
        outcome = AssistRunner(ScriptedProvider(accept_all), config=ON).run(task, make_cases(task), {"timeout_s": 20, "max_calls": 1})
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        with self.assertRaises(AssistRequestError):
            AssistRunner(ScriptedProvider(accept_all), config=ON).run(task, make_cases(task), {"bogus": 1})


class ResponseCheckTests(AssistTestCase):
    def test_coordinate_content_voids_the_whole_response(self) -> None:
        closed = resolve_task()
        echo = EchoTask()
        rows = [
            (closed, make_cases(closed), {"task": closed.task_id, "decisions": [good("c1"), {**good("c2"), "note": "(1203.5, 884.2)"}]}, ["c1", "c2"]),
            (echo, echo_candidates(2), {"accept": ["m1"], "bbox": [0, 0, 10, 10]}, ["m1", "m2"]),
            (echo, echo_candidates(2), {"accept": ["m1"], "extra": [12.5, 40.0]}, ["m1", "m2"]),
            (echo, echo_candidates(2), {"accept": ["m1"], "box": [10.0, 20.0, 30.0, 40.0]}, ["m1", "m2"]),
            (echo, echo_candidates(2), {"accept": ["m1"], "entity_handle": "82D00"}, ["m1", "m2"]),
            (echo, echo_candidates(2), {"accept": ["m1"], "at": {"u": 10.5, "v": 20.5}}, ["m1", "m2"]),
        ]
        for task, candidates, answer, ids in rows:
            with self.subTest(answer=answer), tempfile.TemporaryDirectory() as tmp:
                audit = AssistAuditLog(Path(tmp) / "calls.jsonl")
                outcome = AssistRunner(ScriptedProvider([answer]), config=ON, audit=audit).run(task, candidates)
                self.assertEqual((outcome.status, outcome.meta["reason"], outcome.items), (AssistStatus.INVALID_OUTPUT, "forbidden_content", ()))
                call = audit.read()[0]
                self.assertEqual(call["dropped"], [{"case_id": item_id, "reason": "forbidden_content"} for item_id in ids])

    def test_schema_is_checked_before_coordinates(self) -> None:
        task = resolve_task()
        for poison in ({"bbox": [0, 0, 10, 10]}, {"note": [12.5, 40.0]}, {"handle": "82D00"}):
            with self.subTest(poison=poison):
                answer = {"task": task.task_id, "decisions": [good("c1"), {**good("c2"), **poison}]}
                outcome = AssistRunner(ScriptedProvider([answer]), config=ON).run(task, make_cases(task))
                self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.INVALID_OUTPUT, "schema_mismatch"))

    def test_partial_keeps_verified_batches(self) -> None:
        task = resolve_task(max_cases_per_call=1)
        poisoned = {"task": task.task_id, "decisions": [{**good("c2"), "note": "(1.5, 2.5)"}]}
        provider = ScriptedProvider(lambda request: poisoned if prompt_case_ids(request) == ["c2"] else accept_all(request))
        outcome = AssistRunner(provider, config=ON).run(task, make_cases(task, 2), AssistBudget(max_calls=2))
        self.assertEqual(outcome.status, AssistStatus.PARTIAL)
        self.assertEqual(states(outcome), [("c1", "accepted", None), ("c2", "dropped", "forbidden_content")])
        self.assertEqual(outcome.meta["reason"], "forbidden_content")

    def test_verify_crash_is_invalid_output(self) -> None:
        for error in (KeyError("bindings"), AssertionError("model omitted groups"), TypeError("bad item")):
            with self.subTest(error=type(error).__name__):

                class Crashing(LevelAliasTask):
                    def verify(self, answer, candidates, error=error):
                        raise error

                outcome = AssistRunner(ScriptedProvider([LEVEL_ANSWER]), config=ON).run(Crashing(), level_candidates())
                self.assertEqual((outcome.status, outcome.meta["reason"], outcome.items), (AssistStatus.INVALID_OUTPUT, "verify_error", ()))
                self.assertIn(f"verify raised {type(error).__name__}", outcome.meta["errors"][0])

    def test_verify_that_overruns_is_verify_error(self) -> None:
        class SlowVerify(ClosedChoiceTask):
            thinking = "off"

            def verify(self, answer, candidates):
                time.sleep(1.0)
                return super().verify(answer, candidates)

        task = SlowVerify("drawing.candidate_resolve", "dcr-test-1", "x", enabled_by_default=True)
        started = time.monotonic()
        outcome = AssistRunner(ScriptedProvider(accept_all), config=ON).run(
            task, make_cases(task, 1), AssistBudget(timeout_s=0.3, min_call_s=0.05, abandon_grace_s=0.1)
        )
        elapsed = time.monotonic() - started
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.INVALID_OUTPUT, "verify_error"))
        self.assertIn("batch 1: verify did not finish in the time left", outcome.meta["errors"])
        self.assertLess(elapsed, 0.9)

    def test_verify_after_the_deadline_still_gets_its_minimum(self) -> None:
        class SlowVerify(ClosedChoiceTask):
            thinking = "off"

            def verify(self, answer, candidates):
                time.sleep(0.1)
                return super().verify(answer, candidates)

        self.assertGreater(VERIFY_MIN_S, 0.1)
        clock = FakeClock()
        task = SlowVerify("drawing.candidate_resolve", "dcr-test-1", "x", enabled_by_default=True)
        provider = ScriptedProvider(accept_all, on_call=lambda request: clock.advance(0.35))
        outcome = AssistRunner(provider, config=ON, clock=clock).run(
            task, make_cases(task, 1), AssistBudget(timeout_s=0.3, min_call_s=0.05, abandon_grace_s=0.1)
        )
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertEqual(outcome.meta["errors"], [])

    def test_verify_returning_garbage_is_verify_error(self) -> None:
        for garbage in (None, {"g1": "accepted"}, ["g1"], "g1"):
            with self.subTest(garbage=garbage):

                class Garbage(LevelAliasTask):
                    def verify(self, answer, candidates, garbage=garbage):
                        return garbage

                outcome = AssistRunner(ScriptedProvider([LEVEL_ANSWER]), config=ON).run(Garbage(), level_candidates())
                self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.INVALID_OUTPUT, "verify_error"))

    def test_candidates_with_coordinates_or_refs_are_rejected_even_when_off(self) -> None:
        task = LevelAliasTask()
        for view in (
            {"mentions": [{"id": "m1", "text": "主屋面", "handle": "82D00"}], "literals": []},
            {"mentions": [{"id": "m1", "text": "主屋面", "insert": [10.0, 20.0]}], "literals": []},
            {"mentions": [{"id": "m1", "text": "cad:84194:82D00"}], "literals": []},
            {"mentions": [{"id": "m1", "text": "主屋面", "x": 1}], "literals": []},
            {"mentions": [{"id": "m1", "text": "ground:fact-1@3 的标高"}], "literals": []},
            {"mentions": [{"id": "m1", "text": "主屋面", "entity": "82D00"}], "literals": []},
            {"mentions": [{"id": "m1", "text": "主屋面", "entity_handle": "82D00"}], "literals": []},
            {"mentions": [{"id": "m1", "text": "主屋面", "extent": [10.0, 20.0, 30.0, 40.0]}], "literals": []},
            {"mentions": [{"id": "m1", "text": "主屋面", "at": {"u": 10.5, "v": 20.5}}], "literals": []},
            {"mentions": [{"id": "m1", "text": "(1203.5, 884.2)"}], "literals": []},
        ):
            for config in (ON, AssistConfig()):
                with self.subTest(view=view, enabled=config.assist_enabled):
                    with self.assertRaises(AssistRequestError):
                        AssistRunner(ScriptedProvider([]), config=config).run(task, AssistCandidates(view, context={"axes": []}))

    def test_legitimate_values_reach_the_model(self) -> None:
        view = {
            "mentions": [{"id": "m1", "text": "卫生间"}],
            "literals": [
                {"id": "l1", "text": "卫生间板面标高H-0.050"},
                {"id": "l2", "text": "KZ-1 Φ8@200 C30 P8"},
            ],
            "axes": {"x": ["1", "2", "10"], "y": ["A", "B", "1/A"]},
        }
        provider = ScriptedProvider([{"groups": []}])
        outcome = AssistRunner(provider, config=ON).run(LevelAliasTask(), AssistCandidates(view, {"m1": "cad:84194:9A"}, {"axes": []}))
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertIn("H-0.050", provider.calls[0].prompt)

    def test_images_are_validated(self) -> None:
        task = LevelAliasTask()
        image = AssistImage("i1", render_digits_png("1234"))
        with self.assertRaises(AssistRequestError):
            AssistRunner(ScriptedProvider([]), config=ON).run(task, level_candidates(), images=[b"raw"])
        with self.assertRaises(AssistRequestError):
            many = [AssistImage(f"i{index}", image.data) for index in range(9)]
            AssistRunner(ScriptedProvider([]), config=ON).run(task, level_candidates(), images=many)


class RobustnessTests(AssistTestCase):
    """run() turns every runtime failure into a status; only harness errors (and caller bugs) propagate."""

    def test_halve_raising_is_verify_error(self) -> None:
        class BadHalve(EchoTask):
            def halve(self, candidates):
                raise IndexError("cannot halve")

        outcome = AssistRunner(ScriptedProvider([ProviderReply("{", finish_reason="length")]), config=ON).run(BadHalve(), echo_candidates(4))
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.INVALID_OUTPUT, "verify_error"))
        self.assertIn("halve failed (IndexError)", outcome.meta["errors"][0])

    def test_failing_redactor_withholds_text_and_keeps_the_outcome(self) -> None:
        task = resolve_task()

        def broken(text: str) -> str:
            raise RuntimeError("redactor bug sk-0123456789abcdefghij")

        error = AssistProviderError("unavailable", "auth failed for sk-abcdefghijklmnop1234")
        with tempfile.TemporaryDirectory() as tmp:
            audit = AssistAuditLog(Path(tmp) / "calls.jsonl", redactor=broken)
            good_run = AssistRunner(ScriptedProvider(accept_all), config=ON, audit=audit).run(task, make_cases(task))
            bad_run = AssistRunner(ScriptedProvider([error]), config=ON, audit=audit).run(task, make_cases(task))
        self.assertEqual(good_run.status, AssistStatus.COMPLETED)
        self.assertIn("audit write failed (RuntimeError)", good_run.meta["errors"])
        self.assertEqual(bad_run.status, AssistStatus.UNAVAILABLE)
        rendered = json.dumps(bad_run.meta)
        self.assertNotIn("sk-abcdefghijklmnop1234", rendered)
        self.assertNotIn("sk-0123456789", rendered)

    def test_unwritable_audit_and_broken_cache_are_notes(self) -> None:
        task = resolve_task()
        cache = mock.Mock()
        cache.get.side_effect = OSError("disk gone")
        cache.put.side_effect = OSError("disk gone")
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "file"
            blocker.write_text("x", encoding="utf-8")
            audit = AssistAuditLog(blocker / "calls.jsonl")
            outcome = AssistRunner(ScriptedProvider(accept_all), config=ON, audit=audit, cache=cache).run(task, make_cases(task))
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertIn("cache read: OSError", outcome.meta["errors"])
        self.assertIn("cache write: OSError", outcome.meta["errors"])
        self.assertTrue(any(error.startswith("audit write failed") for error in outcome.meta["errors"]))

    def test_deeply_nested_replies(self) -> None:
        nested = '{"accept": [], "x": ' + "[" * 200 + "]" * 200 + "}"
        outcome = AssistRunner(ScriptedProvider([nested]), config=ON).run(EchoTask(), echo_candidates(1))
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.INVALID_OUTPUT, "malformed_response"))
        bottomless = "[" * 200_000 + "]" * 200_000
        outcome = AssistRunner(ScriptedProvider([bottomless]), config=ON).run(EchoTask(), echo_candidates(1))
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.INVALID_OUTPUT, "invalid_json"))
        deep_level = '{"groups": ' + "[" * 3000 + "]" * 3000 + "}"
        outcome = AssistRunner(ScriptedProvider([deep_level]), config=ON).run(LevelAliasTask(), level_candidates())
        self.assertEqual(outcome.status, AssistStatus.INVALID_OUTPUT)

    def test_odd_provider_replies(self) -> None:
        task = resolve_task()
        answer = json.dumps({"task": task.task_id, "decisions": [good("c1"), good("c2")]})
        with tempfile.TemporaryDirectory() as tmp:
            cache = LLMCache(Path(tmp) / "llm")
            no_usage = AssistRunner(ScriptedProvider([ProviderReply(answer, usage=None, latency_ms=None)]), config=ON, cache=cache).run(task, make_cases(task))
            no_text = AssistRunner(ScriptedProvider([ProviderReply(None)]), config=ON, cache=cache).run(task, make_cases(task, 1))
        self.assertEqual((no_usage.status, no_usage.meta["usage"]), (AssistStatus.COMPLETED, {}))
        self.assertEqual((no_text.status, no_text.meta["reason"]), (AssistStatus.INVALID_OUTPUT, "empty_response"))

        class Odd(ScriptedProvider):
            def complete(self, request):
                self.calls.append(request)
                return {"task": request.task_id}

        odd = AssistRunner(Odd([]), config=ON).run(task, make_cases(task))
        self.assertEqual((odd.status, odd.meta["reason"]), (AssistStatus.UNAVAILABLE, "provider_error"))

    def test_unprintable_and_recursive_provider_errors(self) -> None:
        class Unprintable(Exception):
            def __str__(self) -> str:
                raise ValueError("no")

        task = resolve_task()
        outcome = AssistRunner(ScriptedProvider([Unprintable()]), config=ON).run(task, make_cases(task))
        self.assertEqual(outcome.status, AssistStatus.UNAVAILABLE)
        self.assertIn("unprintable Unprintable", outcome.meta["errors"][0])
        deep = AssistRunner(ScriptedProvider([RecursionError("maximum recursion depth exceeded")]), config=ON).run(task, make_cases(task))
        self.assertEqual((deep.status, deep.meta["reason"]), (AssistStatus.INVALID_OUTPUT, "malformed_response"))

    def test_available_raising_is_not_ready(self) -> None:
        provider = ScriptedProvider(accept_all)

        def broken() -> bool:
            raise RuntimeError("health check failed")

        provider.available = broken
        task = resolve_task()
        outcome = AssistRunner(provider, config=ON).run(task, make_cases(task))
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.UNAVAILABLE, "provider_not_ready"))

    def test_planning_hooks_raising_are_caller_bugs(self) -> None:
        class BadRender(EchoTask):
            def render_candidates(self, candidates):
                raise KeyError("mentions")

        class BadExpected(EchoTask):
            def expected_items(self, candidates):
                return ["stray:1"]

        for task in (BadRender(), BadExpected()):
            with self.subTest(task=type(task).__name__):
                with self.assertRaises(AssistRequestError):
                    AssistRunner(ScriptedProvider([]), config=ON).run(task, echo_candidates(1))

    def test_odd_clocks_cannot_break_a_run(self) -> None:
        def stepping(values):
            readings = iter(values)
            return lambda: next(readings, values[-1])

        def broken() -> float:
            raise OSError("clock unavailable")

        clocks = {
            "frozen": lambda: 1000.0,
            "backwards": stepping([1000.0 - index for index in range(200)]),
            "raising": broken,
            "nan": lambda: float("nan"),
            "not a number": lambda: "soon",
        }
        task = resolve_task(max_cases_per_call=1)
        for name, clock in clocks.items():
            with self.subTest(name):
                outcome = AssistRunner(ScriptedProvider(accept_all), config=ON, clock=clock).run(
                    task, make_cases(task, 2), AssistBudget(timeout_s=10, max_calls=2)
                )
                self.assertEqual(outcome.status, AssistStatus.COMPLETED)

    def test_safe_clock_never_goes_backwards(self) -> None:
        readings = iter([5.0, 3.0, float("nan"), "soon", 7.0, float("inf"), 6.0])
        clock = _SafeClock(lambda: next(readings))
        self.assertEqual([clock() for _ in range(7)], [5.0, 5.0, 5.0, 5.0, 7.0, 7.0, 7.0])

    def test_a_frozen_clock_still_has_a_real_deadline(self) -> None:
        release = threading.Event()

        def hang(request: AssistRequest) -> dict:
            release.wait(5)
            return accept_all(request)

        task = resolve_task()
        started = time.monotonic()
        try:
            outcome = AssistRunner(ScriptedProvider(hang), config=ON, clock=lambda: 1000.0).run(
                task, make_cases(task, 1), AssistBudget(timeout_s=0.3, min_call_s=0.05, abandon_grace_s=0.1)
            )
            elapsed = time.monotonic() - started
        finally:
            release.set()
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.TIMEOUT, "call_timeout"))
        self.assertLess(elapsed, 1.0)

    def test_thread_start_failure_returns_the_slot(self) -> None:
        start = threading.Thread.start

        def refuse(thread: threading.Thread) -> None:
            if thread.name == "assist-call":
                raise RuntimeError("can't start new thread")
            start(thread)

        quota = SessionQuota(max_seconds=60)
        task = resolve_task()
        with mock.patch.object(threading.Thread, "start", refuse):
            outcome = AssistRunner(ScriptedProvider(accept_all), config=ON).run(
                task, make_cases(task, 1), AssistBudget(session=quota)
            )
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.UNAVAILABLE, "internal_error"))
        self.assertEqual(requests_in_flight(), 0)
        self.assertEqual(quota.snapshot()["seconds_reserved"], 0.0)

    def test_harness_errors_propagate_through_the_adapter(self) -> None:
        task = resolve_task()
        with self.assertRaises(ReplayMiss):
            AssistRunner(LLMProviderAdapter(FakeLLMProvider([ReplayMiss("no sample")])), config=ON).run(task, make_cases(task))
        outcome = AssistRunner(LLMProviderAdapter(FakeLLMProvider([AssertionError("backend bug")])), config=ON).run(task, make_cases(task))
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.UNAVAILABLE, "provider_error"))


class BudgetTests(AssistTestCase):
    def test_deadline_stops_further_requests(self) -> None:
        clock = FakeClock()
        task = resolve_task(max_cases_per_call=1)
        provider = ScriptedProvider(accept_all, on_call=lambda request: clock.advance(6.0))
        budget = AssistBudget(timeout_s=20, max_calls=8, call_timeout_s=10, min_call_s=5, max_concurrency=1)
        outcome = AssistRunner(provider, config=ON, clock=clock).run(task, make_cases(task, 4), budget)
        self.assertEqual(outcome.status, AssistStatus.PARTIAL)
        self.assertEqual(len(provider.calls), 3)
        self.assertEqual([request.timeout_s for request in provider.calls], [10.0, 10.0, 8.0])
        self.assertEqual(states(outcome)[3], ("c4", "not_attempted", "budget_exhausted"))
        self.assertEqual(outcome.meta["reason"], "deadline")

    def test_for_tool_deadline_is_75_percent(self) -> None:
        budget = AssistBudget.for_tool(60, max_calls=8, started_at=100.0)
        self.assertEqual((budget.timeout_s, budget.deadline), (45.0, 145.0))
        tracker = BudgetTracker(budget, clock=FakeClock(130.0))
        self.assertEqual(tracker.run_remaining(), 15.0)
        self.assertEqual(tracker.call_timeout(), 15.0)
        self.assertEqual(tracker.abandon_at, 146.0)
        with self.assertRaises(ValueError):
            AssistBudget(timeout_s=0)
        with self.assertRaises(ValueError):
            AssistBudget(max_calls=-1)
        with self.assertRaises(ValueError):
            AssistBudget(split_allowance=-1)
        with self.assertRaises(ValueError):
            AssistBudget(abandon_grace_s=-1)

    def test_session_seconds_stop_requests(self) -> None:
        clock = FakeClock()
        task = resolve_task(max_cases_per_call=1)
        quota = SessionQuota(max_seconds=10)
        provider = ScriptedProvider(accept_all, on_call=lambda request: clock.advance(6.0))
        budget = AssistBudget(timeout_s=40, max_calls=8, min_call_s=5, max_concurrency=1, session=quota)
        outcome = AssistRunner(provider, config=ON, clock=clock).run(task, make_cases(task, 3), budget)
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.PARTIAL, "session_quota"))
        self.assertEqual([request.timeout_s for request in provider.calls], [10.0])
        self.assertEqual(quota.snapshot()["seconds_used"], 6.0)
        self.assertEqual(quota.snapshot()["seconds_reserved"], 0.0)

    def test_session_hooks_without_reservations_keep_the_floor(self) -> None:
        class CheckOnlyQuota:
            def __init__(self) -> None:
                self.charged: list[float] = []

            def admit_request(self) -> bool:
                return True

            def remaining_seconds(self) -> float:
                return 0.5

            def charge(self, seconds: float) -> None:
                self.charged.append(seconds)

        task = resolve_task()
        provider = ScriptedProvider(accept_all)
        quota = CheckOnlyQuota()
        outcome = AssistRunner(provider, config=ON).run(
            task, make_cases(task, 1), AssistBudget(min_call_s=1.0, session=quota)
        )
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.BUDGET_EXHAUSTED, "session_quota"))
        self.assertEqual((provider.calls, quota.charged), ([], []))

    def test_reservations_ask_for_the_min_call_floor(self) -> None:
        quota = StingyQuota()
        tracker = BudgetTracker(AssistBudget(timeout_s=60, min_call_s=1.0, call_timeout_s=30, session=quota), clock=FakeClock())
        self.assertEqual(tracker.admit(), OutcomeReason.SESSION_QUOTA)
        self.assertEqual(quota.reserved, [(30.0, 1.0)])

    def test_refused_admission_returns_the_process_slot(self) -> None:
        task = resolve_task()
        provider = ScriptedProvider(accept_all)
        outcome = AssistRunner(provider, config=ON).run(task, make_cases(task, 1), AssistBudget(session=StingyQuota()))
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.BUDGET_EXHAUSTED, "session_quota"))
        self.assertEqual((requests_in_flight(), provider.calls), (0, []))

    def test_gate_wait_keeps_the_min_call_floor(self) -> None:
        runner = AssistRunner(ScriptedProvider(accept_all), config=ON, clock=FakeClock())
        tracker = BudgetTracker(AssistBudget(timeout_s=10, min_call_s=2, abandon_grace_s=1), clock=FakeClock())
        self.assertAlmostEqual(runner._gate_wait(tracker), 8.0, delta=0.1)
        late = BudgetTracker(AssistBudget(timeout_s=1, min_call_s=2), clock=FakeClock())
        self.assertEqual(runner._gate_wait(late), 0.0)

    def test_deadlines_hold_on_the_real_clock(self) -> None:
        real = {"now": 100.0}
        runner = AssistRunner(ScriptedProvider(accept_all), config=ON, clock=FakeClock())
        with mock.patch("cdm_ir.llm.assist.budget.time") as fake_time:
            fake_time.monotonic.side_effect = lambda: real["now"]
            tracker = BudgetTracker(AssistBudget(timeout_s=10, min_call_s=2, abandon_grace_s=1), clock=FakeClock())
            real["now"] += 5
            self.assertAlmostEqual(runner._gate_wait(tracker), 3.0, delta=0.01)
            self.assertIsNone(tracker.blocked_reason())
            real["now"] += 3.5
            self.assertEqual(tracker.blocked_reason(), OutcomeReason.DEADLINE)
            self.assertAlmostEqual(tracker.abandon_left(), 2.5, delta=0.01)

    def test_a_raising_session_hook_is_an_error_not_a_crash(self) -> None:
        class BrokenSettle(SessionQuota):
            def settle(self, granted: float, used: float) -> None:
                raise RuntimeError("quota store down")

        task = resolve_task()
        outcome = AssistRunner(ScriptedProvider(accept_all), config=ON).run(
            task, make_cases(task, 1), AssistBudget(session=BrokenSettle(max_seconds=60))
        )
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertIn("session settle failed (RuntimeError)", outcome.meta["errors"])

    def test_session_reservations(self) -> None:
        quota = SessionQuota(max_seconds=10)
        self.assertEqual(quota.reserve(4, min_seconds=1), 4)
        self.assertEqual(quota.reserve(8, min_seconds=1), 6)
        self.assertIsNone(quota.reserve(1, min_seconds=0.5))
        self.assertFalse(quota.admit_request())
        quota.settle(4, 1.5)
        self.assertEqual((quota.snapshot()["seconds_used"], quota.snapshot()["seconds_reserved"]), (1.5, 6.0))
        self.assertEqual(quota.remaining_seconds(), 2.5)
        self.assertIsNone(quota.reserve(5, min_seconds=3))

    def test_split_allowance_accounting(self) -> None:
        tracker = BudgetTracker(AssistBudget(max_calls=1, split_allowance=2), clock=FakeClock())
        self.assertEqual((tracker.calls_left(), tracker.calls_left(split=True)), (1, 3))
        self.assertIsInstance(tracker.admit(), tuple)
        self.assertEqual((tracker.calls_left(), tracker.calls_left(split=True)), (0, 2))
        self.assertTrue(tracker.can_split())
        self.assertIsInstance(tracker.admit(split=True), tuple)
        self.assertFalse(tracker.can_split())
        self.assertEqual(tracker.blocked_reason(), OutcomeReason.MAX_CALLS)
        self.assertIsNone(tracker.blocked_reason(split=True))

    def test_requests_in_flight_respect_the_concurrency_limit(self) -> None:
        lock = threading.Lock()
        seen = {"now": 0, "max": 0}

        def slow(request: AssistRequest) -> dict:
            with lock:
                seen["now"] += 1
                seen["max"] = max(seen["max"], seen["now"])
            time.sleep(0.05)
            with lock:
                seen["now"] -= 1
            return accept_all(request)

        task = resolve_task(max_cases_per_call=1)
        outcome = AssistRunner(ScriptedProvider(slow), config=ON).run(
            task, make_cases(task, 6), AssistBudget(max_calls=6, max_concurrency=2)
        )
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertEqual([item.item_id for item in outcome.items], ["c1", "c2", "c3", "c4", "c5", "c6"])
        self.assertLessEqual(seen["max"], 2)


class ConcurrencyTests(AssistTestCase):
    """Hard deadline, one process-wide gate, session seconds reserved at admission (real time, < 2 s)."""

    def test_deadline_is_hard_when_the_provider_ignores_timeouts(self) -> None:
        release = threading.Event()
        delays = {"c1": 0.05, "c2": 1.0, "c3": 1.2, "c4": 1.4}

        def ignores_timeout(request: AssistRequest) -> dict:
            [case_id] = prompt_case_ids(request)
            release.wait(delays[case_id])
            return accept_all(request)

        task = resolve_task(max_cases_per_call=1)
        quota = SessionQuota(max_seconds=60)
        budget = AssistBudget(
            timeout_s=0.3, max_calls=4, max_concurrency=4, call_timeout_s=10, min_call_s=0.05,
            abandon_grace_s=0.3, session=quota,
        )
        before = requests_in_flight()
        started = time.monotonic()
        try:
            outcome = AssistRunner(ScriptedProvider(ignores_timeout), config=on(max_concurrency=4)).run(task, make_cases(task, 4), budget)
            elapsed = time.monotonic() - started
            abandoned = requests_in_flight() - before
        finally:
            release.set()
        self.assertGreaterEqual(elapsed, 0.55)
        self.assertLess(elapsed, 0.95)
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.PARTIAL, "call_timeout"))
        self.assertEqual(
            states(outcome),
            [("c1", "accepted", None)] + [(f"c{index}", "not_attempted", "timeout") for index in (2, 3, 4)],
        )
        self.assertEqual(abandoned, 3)
        self.assertIn("request abandoned after its timeout", " ".join(outcome.meta["errors"]))
        self.assertEqual(quota.snapshot()["seconds_reserved"], 0.0)
        self.assertGreater(quota.snapshot()["seconds_used"], 1.5)

    def test_gate_starvation_is_concurrency_limit_and_spends_nothing(self) -> None:
        entered, release = threading.Event(), threading.Event()

        def hold(request: AssistRequest) -> dict:
            entered.set()
            release.wait(5)
            return accept_all(request)

        task = resolve_task(max_cases_per_call=1)
        holder = threading.Thread(
            target=lambda: AssistRunner(ScriptedProvider(hold), config=on(max_concurrency=2)).run(
                task, make_cases(task, 1), AssistBudget(timeout_s=10)
            )
        )
        holder.start()
        try:
            self.assertTrue(entered.wait(5))
            quota = SessionQuota(max_seconds=60)
            starved_provider = ScriptedProvider(accept_all)
            started = time.monotonic()
            starved = AssistRunner(starved_provider, config=on(max_concurrency=1)).run(
                task, make_cases(task, 2), AssistBudget(timeout_s=0.4, min_call_s=0.1, max_calls=2, session=quota)
            )
            waited = time.monotonic() - started
            roomier = AssistRunner(ScriptedProvider(accept_all), config=on(max_concurrency=2)).run(task, make_cases(task, 1))
        finally:
            release.set()
            holder.join(5)
        self.assertEqual(
            (starved.status, starved.meta["reason"], starved.meta["calls"]),
            (AssistStatus.BUDGET_EXHAUSTED, "concurrency_limit", 0),
        )
        self.assertEqual(starved_provider.calls, [])
        self.assertEqual((quota.snapshot()["seconds_used"], quota.snapshot()["seconds_reserved"]), (0.0, 0.0))
        self.assertLess(waited, 0.9)
        self.assertEqual(roomier.status, AssistStatus.COMPLETED)

    def test_runs_never_exceed_the_process_limit_together(self) -> None:
        lock = threading.Lock()
        seen = {"now": 0, "max": 0}

        def slow(request: AssistRequest) -> dict:
            with lock:
                seen["now"] += 1
                seen["max"] = max(seen["max"], seen["now"])
            time.sleep(0.03)
            with lock:
                seen["now"] -= 1
            return accept_all(request)

        task = resolve_task(max_cases_per_call=1)
        outcomes: list = []

        def go() -> None:
            outcomes.append(
                AssistRunner(ScriptedProvider(slow), config=on(max_concurrency=2)).run(
                    task, make_cases(task, 3), AssistBudget(max_calls=3, max_concurrency=2, timeout_s=10)
                )
            )

        threads = [threading.Thread(target=go) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual([outcome.status for outcome in outcomes], [AssistStatus.COMPLETED] * 3)
        self.assertLessEqual(seen["max"], 2)

    def test_a_hung_call_is_abandoned_at_its_own_timeout(self) -> None:
        release = threading.Event()

        def first_hangs(request: AssistRequest) -> dict:
            if prompt_case_ids(request) == ["c1"]:
                release.wait(5)
            return accept_all(request)

        task = resolve_task(max_cases_per_call=1)
        budget = AssistBudget(
            timeout_s=3.0, max_calls=2, max_concurrency=1, call_timeout_s=0.2, min_call_s=0.05, abandon_grace_s=0.1
        )
        started = time.monotonic()
        try:
            outcome = AssistRunner(ScriptedProvider(first_hangs), config=on(max_concurrency=2)).run(task, make_cases(task, 2), budget)
            elapsed = time.monotonic() - started
        finally:
            release.set()
        self.assertEqual(states(outcome), [("c1", "not_attempted", "timeout"), ("c2", "accepted", None)])
        self.assertLess(elapsed, 1.5)

    def test_the_earliest_overdue_call_is_abandoned_first(self) -> None:
        release = threading.Event()
        sent: dict[str, float] = {}
        started = time.monotonic()

        def script(request: AssistRequest) -> dict:
            [case_id] = prompt_case_ids(request)
            sent[case_id] = time.monotonic() - started
            if case_id == "c2":
                time.sleep(0.6)
            elif case_id in ("c1", "c3"):
                release.wait(5)
            return accept_all(request)

        task = resolve_task(max_cases_per_call=1)
        budget = AssistBudget(
            timeout_s=4.0, max_calls=4, max_concurrency=2, call_timeout_s=0.8, min_call_s=0.05, abandon_grace_s=0.1
        )
        started = time.monotonic()
        try:
            outcome = AssistRunner(ScriptedProvider(script), config=on(max_concurrency=4)).run(task, make_cases(task, 4), budget)
        finally:
            release.set()
        # c1 is overdue at 0.9 s; c3, sent when c2 returned at 0.6 s, at 1.5 s. c4 starts when c1 is given up.
        self.assertLess(sent["c4"], 1.2)
        self.assertEqual(
            states(outcome),
            [("c1", "not_attempted", "timeout"), ("c2", "accepted", None), ("c3", "not_attempted", "timeout"), ("c4", "accepted", None)],
        )

    def test_slots_held_by_abandoned_calls_fail_fast(self) -> None:
        release = threading.Event()

        def hang(request: AssistRequest) -> dict:
            release.wait(5)
            return accept_all(request)

        task = resolve_task(max_cases_per_call=1)
        config = on(max_concurrency=2)
        try:
            first = AssistRunner(ScriptedProvider(hang), config=config).run(
                task, make_cases(task, 1), AssistBudget(timeout_s=0.2, min_call_s=0.05, abandon_grace_s=0.1)
            )
            left_behind = requests_abandoned()
            budget = AssistBudget(
                timeout_s=3.0, max_calls=2, max_concurrency=2, call_timeout_s=0.2, min_call_s=0.05, abandon_grace_s=0.1
            )
            started = time.monotonic()
            second = AssistRunner(ScriptedProvider(hang), config=config).run(task, make_cases(task, 2), budget)
            elapsed = time.monotonic() - started
        finally:
            release.set()
        self.assertEqual((first.status, left_behind), (AssistStatus.TIMEOUT, 1))
        self.assertEqual((second.status, second.meta["reason"], second.meta["calls"]), (AssistStatus.TIMEOUT, "call_timeout", 1))
        self.assertLess(elapsed, 1.5)
        self.assertIn("2 process slot(s) held by abandoned requests", second.meta["errors"])

    def test_a_harness_error_settles_the_other_calls(self) -> None:
        release = threading.Event()

        def script(request: AssistRequest) -> dict:
            if prompt_case_ids(request) == ["c1"]:
                raise ScriptExhausted("script ran out")
            release.wait(5)
            return accept_all(request)

        quota = SessionQuota(max_seconds=60)
        task = resolve_task(max_cases_per_call=1)
        budget = AssistBudget(timeout_s=3.0, max_calls=2, max_concurrency=2, session=quota)
        try:
            with self.assertRaises(ScriptExhausted):
                AssistRunner(ScriptedProvider(script), config=on(max_concurrency=2)).run(task, make_cases(task, 2), budget)
            snapshot = quota.snapshot()
            abandoned = requests_abandoned()
        finally:
            release.set()
        self.assertEqual(snapshot["seconds_reserved"], 0.0)
        self.assertEqual(abandoned, 1)

    def test_concurrent_runs_cannot_overspend_the_session(self) -> None:
        quota = SessionQuota(max_seconds=0.5)

        def honest(request: AssistRequest) -> dict:
            time.sleep(min(0.15, request.timeout_s))
            return accept_all(request)

        task = resolve_task(max_cases_per_call=1)
        outcomes: list = []

        def go() -> None:
            outcomes.append(
                AssistRunner(ScriptedProvider(honest), config=on(max_concurrency=8)).run(
                    task, make_cases(task, 4), AssistBudget(timeout_s=10, max_calls=4, min_call_s=0.05, max_concurrency=4, session=quota)
                )
            )

        threads = [threading.Thread(target=go) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        snapshot = quota.snapshot()
        self.assertGreaterEqual(sum(outcome.meta["calls"] for outcome in outcomes), 1)
        self.assertLessEqual(snapshot["seconds_used"], 0.5)
        self.assertEqual(snapshot["seconds_reserved"], 0.0)
        self.assertIn("session_quota", {outcome.meta["reason"] for outcome in outcomes})


class TruncationTests(AssistTestCase):
    def test_truncated_batch_is_split_in_half_once(self) -> None:
        task = resolve_task()

        def script(request: AssistRequest):
            if len(provider.calls) == 1:
                return ProviderReply(text='{"task": "drawing.cand', finish_reason="length")
            return accept_all(request)

        provider = ScriptedProvider(script)
        budget = AssistBudget(max_calls=3, max_concurrency=1)
        outcome = AssistRunner(provider, config=ON).run(task, make_cases(task, 4), budget)
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertEqual([prompt_case_ids(request) for request in provider.calls], [["c1", "c2", "c3", "c4"], ["c1", "c2"], ["c3", "c4"]])
        self.assertTrue(outcome.meta["split"])
        self.assertEqual(len(outcome.meta["call_refs"]), 3)
        self.assertEqual(outcome.items[0].call_ref, outcome.meta["call_refs"][1])

    def test_split_allowance_lets_a_single_call_budget_split(self) -> None:
        task = resolve_task()

        def script(request: AssistRequest):
            if len(provider.calls) == 1:
                return ProviderReply(text="{", finish_reason="length")
            return accept_all(request)

        provider = ScriptedProvider(script)
        outcome = AssistRunner(provider, config=ON).run(task, make_cases(task, 4), AssistBudget(max_calls=1))
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertEqual(len(provider.calls), 3)
        no_allowance = AssistRunner(ScriptedProvider([ProviderReply(text="{", finish_reason="length")]), config=ON).run(
            task, make_cases(task, 4), AssistBudget(max_calls=1, split_allowance=0)
        )
        self.assertEqual((no_allowance.status, no_allowance.meta["reason"]), (AssistStatus.INVALID_OUTPUT, "truncated"))

    def test_halves_are_not_split_again(self) -> None:
        task = resolve_task()
        provider = ScriptedProvider(lambda request: ProviderReply(text="{", finish_reason="length"))
        outcome = AssistRunner(provider, config=ON).run(task, make_cases(task, 4), AssistBudget(max_calls=8))
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.INVALID_OUTPUT, "truncated"))
        self.assertEqual(len(provider.calls), 3)

    def test_unsplittable_truncation_is_invalid_output(self) -> None:
        task = resolve_task()
        truncated = AssistProviderError("truncated", "finish_reason=length")
        one_case = AssistRunner(ScriptedProvider([truncated]), config=ON).run(task, make_cases(task, 1), AssistBudget(max_calls=4))
        self.assertEqual((one_case.status, one_case.meta["reason"]), (AssistStatus.INVALID_OUTPUT, "truncated"))
        no_budget = AssistRunner(ScriptedProvider([truncated]), config=ON).run(
            task, make_cases(task, 4), AssistBudget(max_calls=1, split_allowance=0)
        )
        self.assertEqual((no_budget.status, no_budget.meta["reason"]), (AssistStatus.INVALID_OUTPUT, "truncated"))

    def test_truncation_by_reasoning_is_not_split(self) -> None:
        rows = [
            ("high", {"reasoning_tokens": 60_000, "completion_tokens": 65_536}, 1),
            ("max", {"reasoning_tokens": 65_536, "completion_tokens": 131_072}, 1),
            ("low", {"reasoning_tokens": 30_000, "completion_tokens": 32_768}, 1),
            ("low", {}, 1),
            ("low", {"reasoning_tokens": 2_000, "completion_tokens": 32_768}, 3),
            ("high", {}, 1),  # share unknown at a thinking level
            ("high", {"reasoning_tokens": 1_000, "completion_tokens": 65_536}, 3),
            ("high", {"reasoning_tokens": 20_000, "completion_tokens": 65_536}, 3),
            ("off", {"reasoning_tokens": 4_000, "completion_tokens": 4_096}, 3),
        ]
        for level, usage, calls in rows:
            with self.subTest(level=level, usage=usage):
                task = resolve_task(thinking=level)

                def script(request: AssistRequest, usage=usage):
                    if len(provider.calls) == 1:
                        return ProviderReply(text="{", finish_reason="length", usage=usage)
                    return accept_all(request)

                provider = ScriptedProvider(script)
                outcome = AssistRunner(provider, config=ON).run(
                    task, make_cases(task, 4), AssistBudget(timeout_s=900, max_calls=1, max_concurrency=1)
                )
                self.assertEqual(len(provider.calls), calls)
                if calls == 1:
                    self.assertEqual(
                        (outcome.status, outcome.meta["reason"], outcome.meta["split"]),
                        (AssistStatus.INVALID_OUTPUT, "reasoning_truncated", False),
                    )
                else:
                    self.assertEqual((outcome.status, outcome.meta["split"]), (AssistStatus.COMPLETED, True))

    def test_backend_truncation_by_reasoning_is_not_split(self) -> None:
        cut = "deepseek output was cut off at max_tokens (finish_reason=length{})"
        rows = [
            (", 130000 of 131072 output tokens were reasoning", 1),
            (", 5 of ? output tokens were reasoning", 1),
            ("", 1),
            (", 2000 of 131072 output tokens were reasoning", 3),
        ]
        task = resolve_task(thinking="max")
        for spent, calls in rows:
            with self.subTest(spent=spent):
                fake = FakeLLMProvider([HttpBackendError("truncated", cut.format(spent)), answer_prompt, answer_prompt])
                outcome = AssistRunner(LLMProviderAdapter(fake), config=ON).run(
                    task, make_cases(task, 4), AssistBudget(timeout_s=900, max_calls=1)
                )
                self.assertEqual(len(fake.calls), calls)
                expected = "reasoning_truncated" if calls == 1 else None
                self.assertEqual(outcome.meta["reason"], expected)


class ThinkingLevelTests(AssistTestCase):
    def test_level_budgets(self) -> None:
        # Literals on purpose: these budgets are part of every request hash, so a change
        # in the backend's defaults must not move them silently.
        expected = {
            "off": (20.0, 2.0, 4096, 120.0),
            "low": (300.0, 60.0, 32_768, 600.0),
            "high": (300.0, 60.0, 65_536, 600.0),
            "max": (600.0, 120.0, 131_072, 1200.0),
        }
        self.assertEqual(tuple(LEVEL_BUDGETS), ("off", "low", "high", "max"))
        for level, row in expected.items():
            budget = level_budget(level)
            self.assertEqual((budget.call_timeout_s, budget.min_call_s, budget.max_tokens, budget.session_s), row, level)
        # longest measured call at max: 314 s
        self.assertGreater(level_budget("max").call_timeout_s, 314.0)
        with self.assertRaises(ValueError):
            level_budget("extreme")

    def test_requests_carry_the_task_level_and_its_budgets(self) -> None:
        for level in llm_settings.HTTP_THINKING_LEVELS:
            with self.subTest(level=level):
                task = resolve_task(thinking=level)
                fake = FakeLLMProvider([answer_prompt])
                outcome = AssistRunner(LLMProviderAdapter(fake), config=ON).run(
                    task, make_cases(task), AssistBudget(timeout_s=900)
                )
                [call] = fake.calls
                budget = level_budget(level)
                self.assertEqual(outcome.status, AssistStatus.COMPLETED)
                self.assertEqual((call["thinking"], call["max_tokens"], call["timeout_s"]), (level, budget.max_tokens, budget.call_timeout_s))
                self.assertEqual(outcome.meta["thinking"], level)
                self.assertEqual(outcome.meta["reasoning_effort"], "none" if level == "off" else level)
                [request] = AssistRunner(LLMProviderAdapter(fake)).preview(task, make_cases(task))
                self.assertEqual((request.thinking, request.max_tokens), (level, budget.max_tokens))
                self.assertEqual(request.identity["max_tokens"], budget.max_tokens)
                self.assertEqual(
                    request.identity["params"],
                    openai_http.wire_parameters(json_mode=True, thinking=level),
                )

    def audited_call(self, provider: Any, task: Any) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as tmp:
            audit = AssistAuditLog(Path(tmp) / "calls.jsonl")
            AssistRunner(provider, config=ON, audit=audit).run(task, make_cases(task), AssistBudget(timeout_s=900))
            [call] = [record for record in audit.read() if record["record_type"] == "AssistCall"]
        return call

    def test_call_lines_say_the_level_and_budget_each_request_ran_at(self) -> None:
        for level in llm_settings.HTTP_THINKING_LEVELS:
            with self.subTest(level=level):
                call = self.audited_call(LLMProviderAdapter(FakeLLMProvider([answer_prompt])), resolve_task(thinking=level))
                self.assertEqual((call["thinking"], call["max_tokens"]), (level, level_budget(level).max_tokens))

    def test_call_lines_say_the_budget_after_the_backend_cap(self) -> None:
        fake = FakeLLMProvider([answer_prompt])
        with mock.patch.object(llm_settings, "HTTP_MAX_TOKENS_LIMIT", 50_000):
            call = self.audited_call(LLMProviderAdapter(fake), resolve_task(thinking="max"))
        self.assertEqual(fake.calls[0]["max_tokens"], level_budget("max").max_tokens)  # asked of the backend
        self.assertEqual((call["thinking"], call["max_tokens"]), ("max", 50_000))  # what it sends

    def test_a_provider_at_its_own_settings_leaves_them_null(self) -> None:
        call = self.audited_call(ScriptedProvider(accept_all), resolve_task(thinking="high"))
        self.assertEqual((call["thinking"], call["max_tokens"]), (None, None))

    def test_the_level_is_part_of_the_request_hash(self) -> None:
        for provider in (ScriptedProvider([]), LLMProviderAdapter(FakeLLMProvider([]))):
            with self.subTest(provider=type(provider).__name__):
                hashes = {
                    level: AssistRunner(provider).preview(resolve_task(thinking=level), make_cases(resolve_task()))[0].request_hash
                    for level in llm_settings.HTTP_THINKING_LEVELS
                }
                self.assertEqual(len(set(hashes.values())), len(hashes))

    def test_a_window_below_the_level_floor_sends_nothing(self) -> None:
        rows = [("high", 30.0), ("high", 60.0), ("max", 60.0), ("max", 150.0)]
        for level, tool_timeout_s in rows:
            with self.subTest(level=level, tool_timeout_s=tool_timeout_s):
                task = resolve_task(thinking=level)
                provider = ScriptedProvider(accept_all)
                outcome = AssistRunner(provider, config=ON).run(
                    task, make_cases(task), AssistBudget.for_tool(tool_timeout_s, max_calls=1)
                )
                self.assertEqual(
                    (outcome.status, outcome.meta["reason"]),
                    (AssistStatus.BUDGET_EXHAUSTED, "budget_too_small_for_level"),
                )
                self.assertEqual(provider.calls, [])
        capped = ScriptedProvider(accept_all)
        task = resolve_task(thinking="high")
        outcome = AssistRunner(capped, config=ON).run(task, make_cases(task), AssistBudget(timeout_s=600, call_timeout_s=30))
        self.assertEqual(outcome.meta["reason"], "budget_too_small_for_level")
        self.assertEqual(capped.calls, [])
        for level, tool_timeout_s in (("off", 30.0), ("high", 120.0), ("max", 200.0)):
            with self.subTest(level=level, tool_timeout_s=tool_timeout_s):
                task = resolve_task(thinking=level)
                outcome = AssistRunner(ScriptedProvider(accept_all), config=ON).run(
                    task, make_cases(task), AssistBudget.for_tool(tool_timeout_s, max_calls=1)
                )
                self.assertEqual(outcome.status, AssistStatus.COMPLETED)

    def test_a_vision_run_below_the_level_floor_sends_no_probe(self) -> None:
        class MaxTranscribe(TranscribeTask):
            thinking = "max"

        image = AssistImage("i1", render_digits_png("1357"))
        candidates = AssistCandidates({"images": [{"image_id": "i1"}]}, {"i1": "plan-image:" + image.sha256})
        provider = LiveScriptedProvider(lambda request: {"digits": "0000"}, model="deepseek-flash", backend="deepseek")
        outcome = AssistRunner(provider, config=VISION_ON, vision_check=VisionSelfCheck()).run(
            MaxTranscribe(), candidates, AssistBudget.for_tool(60, max_calls=1), images=[image]
        )
        self.assertEqual(outcome.meta["reason"], "budget_too_small_for_level")
        self.assertEqual(provider.calls, [])

    def test_an_explicit_floor_cannot_go_below_the_level(self) -> None:
        def tracker(level: str = "off", **budget: Any) -> BudgetTracker:
            return BudgetTracker(AssistBudget(timeout_s=900, **budget), clock=FakeClock(), level=level)

        self.assertEqual((tracker().floor, tracker().call_cap), (2.0, 20.0))
        self.assertEqual(tracker(min_call_s=0.5).floor, 0.5)
        self.assertEqual(tracker("high", min_call_s=1.0).floor, 60.0)
        self.assertEqual(tracker("high", min_call_s=90.0).floor, 90.0)
        self.assertEqual((tracker("max").floor, tracker("max").call_cap), (120.0, 600.0))
        self.assertEqual(tracker("max", call_timeout_s=400).call_cap, 400.0)
        self.assertFalse(tracker("max").too_small_for_level())
        self.assertTrue(tracker("max", call_timeout_s=100).too_small_for_level())
        self.assertFalse(tracker("off", call_timeout_s=1).too_small_for_level())
        with self.assertRaises(ValueError):
            tracker("extreme")

    def test_a_raised_floor_is_the_floor_of_the_early_refusal(self) -> None:
        def tracker(**budget: Any) -> BudgetTracker:
            return BudgetTracker(AssistBudget(**budget), clock=FakeClock(), level="high")

        self.assertFalse(tracker(timeout_s=80).too_small_for_level())
        self.assertTrue(tracker(timeout_s=80, min_call_s=90).too_small_for_level())
        self.assertTrue(tracker(timeout_s=900, call_timeout_s=80, min_call_s=90).too_small_for_level())
        self.assertFalse(tracker(timeout_s=900, call_timeout_s=95, min_call_s=90).too_small_for_level())
        task = resolve_task(thinking="high")
        provider = ScriptedProvider(accept_all)
        outcome = AssistRunner(provider, config=ON).run(task, make_cases(task), AssistBudget(timeout_s=80, min_call_s=90))
        self.assertEqual(
            (outcome.status, outcome.meta["reason"]), (AssistStatus.BUDGET_EXHAUSTED, "budget_too_small_for_level")
        )
        self.assertEqual(provider.calls, [])

    def test_session_quota_follows_the_level(self) -> None:
        self.assertEqual(ON.new_session_quota().max_seconds, 120.0)
        self.assertEqual(ON.new_session_quota("low").max_seconds, 600.0)
        self.assertEqual(ON.new_session_quota("high").max_seconds, 600.0)
        self.assertEqual(ON.new_session_quota("max").max_seconds, 1200.0)

    def test_thinking_batches_wait_for_the_session_instead_of_skipping(self) -> None:
        # Every request reserves its whole timeout (300 s at low/high, 600 s at max) and a
        # session holds two of them: the third batch waits for one to settle.
        lock = threading.Lock()
        live = {"now": 0, "peak": 0}

        def fast(request: AssistRequest) -> dict:
            with lock:
                live["now"] += 1
                live["peak"] = max(live["peak"], live["now"])
            time.sleep(0.05)
            with lock:
                live["now"] -= 1
            return accept_all(request)

        for level in ("low", "high", "max"):
            with self.subTest(level=level):
                live.update(now=0, peak=0)
                task = resolve_task(thinking=level, max_cases_per_call=1)
                quota = ON.new_session_quota(level)
                self.assertTrue(quota.begin_tool_call())
                provider = ScriptedProvider(fast)
                outcome = AssistRunner(provider, config=ON).run(
                    task, make_cases(task, 4), AssistBudget(timeout_s=900, max_calls=4, max_concurrency=4, session=quota)
                )
                self.assertEqual(outcome.status, AssistStatus.COMPLETED)
                self.assertEqual([state for _, state, _ in states(outcome)], ["accepted"] * 4)
                self.assertEqual(len(provider.calls), 4)
                self.assertLessEqual(live["peak"], 2)
                self.assertEqual(quota.snapshot()["seconds_reserved"], 0.0)

    def test_a_session_that_cannot_fit_another_request_still_skips(self) -> None:
        task = resolve_task(thinking="high", max_cases_per_call=1)
        quota = SessionQuota(max_seconds=650)
        provider = ScriptedProvider(accept_all, on_call=lambda request: time.sleep(0.02))
        outcome = AssistRunner(provider, config=ON).run(
            task, make_cases(task, 3), AssistBudget(timeout_s=900, max_calls=3, max_concurrency=4, session=quota)
        )
        # 650 s fit two 300 s reservations; with both settled, 650 s minus what they used is
        # still enough, so all three run.
        self.assertEqual((outcome.status, len(provider.calls)), (AssistStatus.COMPLETED, 3))
        spent = SessionQuota(max_seconds=650)
        spent.charge(600)
        refused = ScriptedProvider(accept_all)
        outcome = AssistRunner(refused, config=ON).run(
            task, make_cases(task, 3), AssistBudget(timeout_s=900, max_calls=3, max_concurrency=4, session=spent)
        )
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.BUDGET_EXHAUSTED, "session_quota"))
        self.assertEqual(refused.calls, [])

    def test_thinking_runs_hold_no_more_slots_than_the_backend_gives_thinking(self) -> None:
        lock = threading.Lock()
        live = {"now": 0, "peak": 0}

        def slow(request: AssistRequest) -> dict:
            with lock:
                live["now"] += 1
                live["peak"] = max(live["peak"], live["now"])
            time.sleep(0.2)
            with lock:
                live["now"] -= 1
            return accept_all(request)

        wide = on(max_concurrency=16)
        for level in ("high", "off"):
            with self.subTest(level=level), mock.patch("cdm_ir.llm.assist.runner.thinking_slots", return_value=2):
                live.update(now=0, peak=0)
                task = resolve_task(thinking=level, max_cases_per_call=1)
                outcome = AssistRunner(ScriptedProvider(slow), config=wide).run(
                    task, make_cases(task, 4), AssistBudget(timeout_s=900, max_calls=4, max_concurrency=8)
                )
                self.assertEqual(outcome.status, AssistStatus.COMPLETED)
                if level == "off":
                    self.assertGreater(live["peak"], 2)
                else:
                    self.assertLessEqual(live["peak"], 2)
        with mock.patch.object(llm_settings, "MAX_CONCURRENT_THINKING_CALLS", 3):
            self.assertEqual(thinking_slots(), 3)
        self.assertEqual(thinking_slots(), llm_settings.MAX_CONCURRENT_THINKING_CALLS)

    def test_session_quota_book_keeps_one_quota_per_session_and_level(self) -> None:
        book = SessionQuotaBook()
        high = book.for_session("s1", "high")
        self.assertIs(book.for_session("s1", "high"), high)
        self.assertEqual(
            (high.max_seconds, book.for_session("s1").max_seconds, book.for_session("s1", "max").max_seconds),
            (600.0, 120.0, 1200.0),
        )
        self.assertIsNot(book.for_session("s2", "high"), high)
        limited = on(project=ProjectAssistSettings(enabled=True, max_calls_per_session=3))
        self.assertEqual(SessionQuotaBook(limited.new_session_quota).for_session("s1", "low").max_tool_calls, 3)
        small = SessionQuotaBook(max_sessions=2)
        first = small.for_session("a")
        second = small.for_session("b")
        small.for_session("a", "high")
        small.for_session("c")
        self.assertIs(small.for_session("a"), first)
        self.assertIsNot(small.for_session("b"), second)
        with self.assertRaises(ValueError):
            book.for_session("s1", "extreme")
        with self.assertRaises(ValueError):
            SessionQuotaBook(max_sessions=0)

    def test_unknown_levels_are_caller_errors(self) -> None:
        for level in ("extreme", "MAX", "", 3):
            with self.subTest(level=level), self.assertRaises(AssistRequestError):
                AssistRunner(ScriptedProvider([])).preview(resolve_task(thinking=level), make_cases(resolve_task()))

    def test_an_illegal_environment_level_breaks_no_construction(self) -> None:
        task = resolve_task()
        with mock.patch.dict(os.environ, {"CDM_IR_LLM_HTTP_THINKING": "bogus"}):
            adapter = LLMProviderAdapter(FakeLLMProvider([answer_prompt]))
            replay = ReplayProvider(FIXTURE_DIR)
            outcome = AssistRunner(adapter, config=ON).run(task, make_cases(task))
            self.assertIsNotNone(AssistRunner(replay).preview(task, make_cases(task))[0].identity)
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertEqual((adapter.provider.calls[0]["thinking"], adapter.provider.calls[0]["max_tokens"]), ("off", 4096))

    def test_a_failing_request_identity_is_a_caller_error(self) -> None:
        task = resolve_task()

        def broken(**call: Any) -> dict[str, Any]:
            raise ValueError("base_url must not embed credentials")

        for identity in (broken, lambda **call: ["not", "a", "mapping"]):
            with self.subTest(identity=identity), self.assertRaises(AssistRequestError):
                AssistRunner(ScriptedProvider([], identity=identity)).preview(task, make_cases(task))


class CacheTests(AssistTestCase):
    def test_cache_hit_returns_identical_outcome(self) -> None:
        task = resolve_task()
        cases = make_cases(task, 2)
        answer = {"task": task.task_id, "decisions": [good("c1"), {**good("c2"), "value_text": "P10"}]}
        with tempfile.TemporaryDirectory() as tmp:
            provider = ScriptedProvider([answer])
            runner = AssistRunner(provider, config=ON, cache=LLMCache(Path(tmp) / "llm"))
            first = runner.run(task, cases)
            second = runner.run(task, cases)
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual((first.status, first.items), (second.status, second.items))
        self.assertEqual((first.meta["cache_hit"], second.meta["cache_hit"]), (False, True))
        self.assertEqual((second.meta["cache"], second.meta["calls"]), ({"hits": 1, "misses": 0}, 0))
        self.assertEqual(first.meta["call_ref"], second.meta["call_ref"])

    def test_cached_responses_are_verified_again_on_read(self) -> None:
        task = LevelAliasTask()
        with tempfile.TemporaryDirectory() as tmp:
            provider = ScriptedProvider([LEVEL_ANSWER])
            runner = AssistRunner(provider, config=ON, cache=LLMCache(Path(tmp) / "llm"))
            before = runner.run(task, level_candidates())
            after = runner.run(task, level_candidates(axes=("9", "10")))
        self.assertTrue(after.meta["cache_hit"])
        self.assertEqual(states(before)[3], ("g2.b1", "accepted", None))
        self.assertEqual(states(after)[3], ("g2.b1", "dropped", "option_not_in_closed_set"))

    def test_deterministic_provider_failures_are_cached_as_negative_entries(self) -> None:
        task = resolve_task()
        for kind, reason in (("schema_mismatch", "schema_mismatch"), ("invalid_json", "invalid_json")):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                fake = FakeLLMProvider([HttpBackendError(kind, "response does not match: '抗渗等级P8'"), answer_prompt])
                runner = AssistRunner(LLMProviderAdapter(fake), config=ON, cache=LLMCache(Path(tmp) / "llm"))
                first = runner.run(task, make_cases(task))
                second = runner.run(task, make_cases(task))
                self.assertEqual(len(fake.calls), 1)
                for outcome in (first, second):
                    self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.INVALID_OUTPUT, reason))
                self.assertEqual((first.meta["cache_hit"], second.meta["cache_hit"], second.meta["calls"]), (False, True, 0))
                self.assertNotIn("抗渗等级", json.dumps(first.meta, ensure_ascii=False))

    def test_negative_entries_expire(self) -> None:
        task = resolve_task()
        now = {"t": 1_000_000.0}
        for ttl, later, calls in ((3600.0, 1800.0, 1), (3600.0, 3601.0, 2), (0.0, 1.0, 2), (3600.0, -5.0, 2)):
            with self.subTest(ttl=ttl, later=later), tempfile.TemporaryDirectory() as tmp:
                fake = FakeLLMProvider([HttpBackendError("invalid_json", "not JSON"), answer_prompt])
                runner = AssistRunner(
                    LLMProviderAdapter(fake), config=ON, cache=LLMCache(Path(tmp) / "llm"),
                    negative_cache_ttl_s=ttl, wall_clock=lambda: now["t"],
                )
                now["t"] = 1_000_000.0
                first = runner.run(task, make_cases(task))
                now["t"] += later
                second = runner.run(task, make_cases(task))
                self.assertEqual(first.meta["reason"], "invalid_json")
                self.assertEqual(len(fake.calls), calls)
                self.assertEqual(second.status, AssistStatus.INVALID_OUTPUT if calls == 1 else AssistStatus.COMPLETED)
        with tempfile.TemporaryDirectory() as tmp:
            cache = LLMCache(Path(tmp) / "llm")
            fake = FakeLLMProvider([HttpBackendError("invalid_json", "not JSON"), answer_prompt])
            keeps = AssistRunner(LLMProviderAdapter(fake), config=ON, cache=cache, wall_clock=lambda: 5000.0)
            ignores = AssistRunner(
                LLMProviderAdapter(fake), config=ON, cache=cache, negative_cache_ttl_s=0, wall_clock=lambda: 5000.0
            )
            self.assertEqual(keeps.run(task, make_cases(task)).meta["reason"], "invalid_json")
            self.assertEqual(ignores.run(task, make_cases(task)).status, AssistStatus.COMPLETED)
            self.assertEqual(len(fake.calls), 2)
        with self.assertRaises(ValueError):
            AssistRunner(None, negative_cache_ttl_s=-1)
        with self.assertRaises(ValueError):
            AssistRunner(None, cache_timeout_s=0)

    def test_failures_the_runner_decides_are_cached_as_expiring_markers(self) -> None:
        closed = resolve_task()
        echo = EchoTask()
        deep: Any = "x"
        for _ in range(70):
            deep = [deep]
        rows = [
            ("invalid_json", closed, make_cases(closed, 1), "not json"),
            ("schema_mismatch", closed, make_cases(closed, 1), json.dumps({"task": closed.task_id})),
            (
                "forbidden_content",
                closed,
                make_cases(closed, 1),
                json.dumps({"task": closed.task_id, "decisions": [{**good("c1"), "note": "(1203.5, 884.2)"}]}),
            ),
            ("malformed_response", echo, echo_candidates(1), json.dumps({"accept": ["m1"], "extra": deep})),
        ]
        answers = {closed.task_id: {"task": closed.task_id, "decisions": [good("c1")]}, echo.task_id: {"accept": ["m1"]}}
        now = {"t": 1_000_000.0}
        for reason, task, candidates, bad in rows:
            for ttl, later, calls in ((3600.0, 1800.0, 1), (3600.0, 3601.0, 2), (0.0, 1.0, 2)):
                with self.subTest(reason=reason, ttl=ttl, later=later), tempfile.TemporaryDirectory() as tmp:
                    provider = ScriptedProvider([bad, answers[task.task_id]])
                    cache = LLMCache(Path(tmp) / "llm")
                    runner = AssistRunner(
                        provider, config=ON, cache=cache, negative_cache_ttl_s=ttl, wall_clock=lambda: now["t"]
                    )
                    now["t"] = 1_000_000.0
                    first = runner.run(task, candidates)
                    stored = cache.get(base_key=base_key(runner, task, candidates), sample_index=0)
                    now["t"] += later
                    second = runner.run(task, candidates)
                    self.assertEqual((first.status, first.meta["reason"]), (AssistStatus.INVALID_OUTPUT, reason))
                    if ttl:
                        self.assertTrue(stored["response_text"].startswith("\x00assist-negative:"))
                        self.assertNotIn(bad[:40], stored["response_text"])
                    else:
                        self.assertIsNone(stored)
                    self.assertEqual(len(provider.calls), calls)
                    if calls == 1:
                        self.assertEqual(
                            (second.status, second.meta["reason"], second.meta["cache_hit"]),
                            (AssistStatus.INVALID_OUTPUT, reason, True),
                        )
                    else:
                        self.assertEqual(second.status, AssistStatus.COMPLETED)

    def test_a_cached_forbidden_reply_keeps_its_item_reason(self) -> None:
        task = resolve_task(max_cases_per_call=1)
        poisoned = {"task": task.task_id, "decisions": [{**good("c2"), "note": "(1.5, 2.5)"}]}
        provider = ScriptedProvider(lambda request: poisoned if prompt_case_ids(request) == ["c2"] else accept_all(request))
        with tempfile.TemporaryDirectory() as tmp:
            runner = AssistRunner(provider, config=ON, cache=LLMCache(Path(tmp) / "llm"))
            first = runner.run(task, make_cases(task, 2), AssistBudget(max_calls=2))
            second = runner.run(task, make_cases(task, 2), AssistBudget(max_calls=2))
        self.assertEqual(len(provider.calls), 2)
        for outcome in (first, second):
            self.assertEqual(outcome.status, AssistStatus.PARTIAL)
            self.assertEqual(states(outcome), [("c1", "accepted", None), ("c2", "dropped", "forbidden_content")])
        self.assertEqual(second.meta["cache"], {"hits": 2, "misses": 0})

    def test_negative_markers_of_other_kinds_are_misses(self) -> None:
        task = resolve_task()
        cases = make_cases(task, 1)
        markers = [
            ({"kind": "timeout", "reason": "call_timeout"}, 1),
            ({"kind": "invalid_output", "reason": "call_timeout"}, 1),
            ({"kind": "rate_limited", "reason": "invalid_json"}, 1),
            ({"kind": "invalid_output", "reason": "empty_response"}, 1),
            ({"kind": "invalid_output", "reason": "truncated"}, 1),
            ({"kind": "invalid_output", "reason": "invalid_json"}, 0),
        ]
        for marker, calls in markers:
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as tmp:
                cache = LLMCache(Path(tmp) / "llm")
                provider = ScriptedProvider(accept_all)
                runner = AssistRunner(provider, config=ON, cache=cache, wall_clock=lambda: 5000.0)
                cache.put(
                    base_key=base_key(runner, task, cases),
                    sample_index=0,
                    prompt="p",
                    schema_canonical=None,
                    model="scripted-model",
                    reasoning_effort="none",
                    response_text="\x00assist-negative:" + json.dumps({**marker, "at": 5000.0}),
                )
                outcome = runner.run(task, cases)
                self.assertEqual(len(provider.calls), calls)
                self.assertEqual(outcome.status, AssistStatus.COMPLETED if calls else AssistStatus.INVALID_OUTPUT)

    def test_thinking_levels_cache_no_failures(self) -> None:
        budget = AssistBudget(timeout_s=300)
        for level in ("low", "high", "max"):
            task = resolve_task(thinking=level)
            answer = {"task": task.task_id, "decisions": [good("c1")]}
            for bad in ("not json", json.dumps({"task": task.task_id})):
                with self.subTest(level=level, bad=bad), tempfile.TemporaryDirectory() as tmp:
                    provider = ScriptedProvider([bad, answer])
                    cache = LLMCache(Path(tmp) / "llm")
                    runner = AssistRunner(provider, config=ON, cache=cache)
                    first = runner.run(task, make_cases(task, 1), budget)
                    self.assertIsNone(cache.get(base_key=base_key(runner, task, make_cases(task, 1)), sample_index=0))
                    second = runner.run(task, make_cases(task, 1), budget)
                    third = runner.run(task, make_cases(task, 1), budget)
                    self.assertEqual(
                        (first.status, second.status, third.status),
                        (AssistStatus.INVALID_OUTPUT, AssistStatus.COMPLETED, AssistStatus.COMPLETED),
                    )
                    self.assertEqual((len(provider.calls), third.meta["cache_hit"]), (2, True))
            with self.subTest(level=level, backend="adapter"), tempfile.TemporaryDirectory() as tmp:
                fake = FakeLLMProvider([HttpBackendError("invalid_json", "not JSON"), answer_prompt])
                runner = AssistRunner(LLMProviderAdapter(fake), config=ON, cache=LLMCache(Path(tmp) / "llm"))
                self.assertEqual(runner.run(task, make_cases(task), budget).meta["reason"], "invalid_json")
                self.assertEqual(runner.run(task, make_cases(task), budget).status, AssistStatus.COMPLETED)
                self.assertEqual(len(fake.calls), 2)
            with self.subTest(level=level, marker="planted"), tempfile.TemporaryDirectory() as tmp:
                cache = LLMCache(Path(tmp) / "llm")
                provider = ScriptedProvider([answer])
                runner = AssistRunner(provider, config=ON, cache=cache, wall_clock=lambda: 5000.0)
                cache.put(
                    base_key=base_key(runner, task, make_cases(task, 1)),
                    sample_index=0,
                    prompt="p",
                    schema_canonical=None,
                    model="scripted-model",
                    reasoning_effort=level,
                    response_text="\x00assist-negative:" + json.dumps({"kind": "invalid_output", "reason": "invalid_json", "at": 5000.0}),
                )
                self.assertEqual(runner.run(task, make_cases(task, 1), budget).status, AssistStatus.COMPLETED)
                self.assertEqual(len(provider.calls), 1)

    def test_a_slow_cache_is_a_miss(self) -> None:
        gate = threading.Event()

        class SlowCache:
            def get(self, **kwargs: Any) -> None:
                gate.wait(5)

            def put(self, **kwargs: Any) -> None:
                gate.wait(5)

        task = resolve_task()
        runner = AssistRunner(ScriptedProvider(accept_all), config=ON, cache=SlowCache(), cache_timeout_s=0.1)
        started = time.monotonic()
        try:
            first = runner.run(task, make_cases(task, 1))
            second = runner.run(task, make_cases(task, 1))
            elapsed = time.monotonic() - started
        finally:
            gate.set()
        self.assertEqual((first.status, second.status), (AssistStatus.COMPLETED, AssistStatus.COMPLETED))
        self.assertLess(elapsed, 1.0)
        self.assertEqual(first.meta["errors"], ["cache read: timed out after 0.1 s", "cache write: timed out after 0.1 s"])
        self.assertEqual(
            second.meta["errors"],
            ["cache read: skipped (earlier cache calls still running)", "cache write: skipped (earlier cache calls still running)"],
        )

    def test_transport_and_incomplete_failures_are_not_cached(self) -> None:
        task = resolve_task()
        failures = [
            HttpBackendError("timeout", "read timed out"),
            HttpBackendError("rate_limited", "429"),
            HttpBackendError("server_error", "502"),
            HttpBackendError("empty", "no content"),
            HttpBackendError("incomplete", "finish_reason=content_filter"),
            HttpBackendError("malformed", "deepseek response has no choices"),
            llm_response(json.dumps({"task": task.task_id, "decisions": [good("c1")]}), finish_reason="content_filter"),
        ]
        for failure in failures:
            with self.subTest(failure=getattr(failure, "kind", "content_filter")), tempfile.TemporaryDirectory() as tmp:
                fake = FakeLLMProvider([failure, answer_prompt])
                cache = LLMCache(Path(tmp) / "llm")
                runner = AssistRunner(LLMProviderAdapter(fake), config=ON, cache=cache)
                first = runner.run(task, make_cases(task, 1))
                stored = cache.get(base_key=base_key(runner, task, make_cases(task, 1)), sample_index=0)
                second = runner.run(task, make_cases(task, 1))
                self.assertNotEqual(first.status, AssistStatus.COMPLETED)
                self.assertIsNone(stored)
                self.assertEqual(second.status, AssistStatus.COMPLETED)
                self.assertEqual(len(fake.calls), 2)

    def test_empty_and_incomplete_scripted_replies_are_not_cached(self) -> None:
        task = resolve_task()
        valid = json.dumps({"task": task.task_id, "decisions": [good("c1")]})
        for failed in (ProviderReply(""), ProviderReply(valid, finish_reason="content_filter")):
            with self.subTest(finish_reason=failed.finish_reason), tempfile.TemporaryDirectory() as tmp:
                provider = ScriptedProvider([failed, valid])
                cache = LLMCache(Path(tmp) / "llm")
                runner = AssistRunner(provider, config=ON, cache=cache)
                self.assertEqual(runner.run(task, make_cases(task, 1)).status, AssistStatus.INVALID_OUTPUT)
                self.assertIsNone(cache.get(base_key=base_key(runner, task, make_cases(task, 1)), sample_index=0))
                self.assertEqual(runner.run(task, make_cases(task, 1)).status, AssistStatus.COMPLETED)
                self.assertEqual(len(provider.calls), 2)

    def test_request_hash_covers_the_whole_request_identity(self) -> None:
        task = resolve_task()
        cases = make_cases(task)
        image = AssistImage("i1", render_digits_png("4821"))

        def request_hash(provider, task=task, cases=cases, images=()) -> str:
            return AssistRunner(provider).preview(task, cases, images)[0].request_hash

        base = request_hash(ScriptedProvider([]))
        self.assertEqual(base, request_hash(ScriptedProvider([])))
        self.assertNotEqual(base, request_hash(ScriptedProvider([], model="other-model")))
        self.assertNotEqual(base, request_hash(ScriptedProvider([], backend="deepseek")))
        self.assertNotEqual(base, request_hash(ScriptedProvider([], request_params={"temperature": 0.5})))
        self.assertNotEqual(base, request_hash(ScriptedProvider([], reasoning_effort="high")))
        self.assertNotEqual(base, request_hash(ScriptedProvider([], base_url="https://proxy.example.invalid/v1")))
        bumped = resolve_task(prompt_version="dcr-test-2")
        self.assertNotEqual(base, request_hash(ScriptedProvider([]), bumped, make_cases(bumped)))
        with_image = request_hash(ScriptedProvider([]), images=[image])
        self.assertNotEqual(base, with_image)
        self.assertNotEqual(with_image, request_hash(ScriptedProvider([], image_preparation={"version": 99}), images=[image]))
        self.assertEqual(base, request_hash(ScriptedProvider([], image_preparation={"version": 99})))

    def test_http_identity_is_the_backends_request_identity(self) -> None:
        off = backend_request_identity("deepseek", thinking="off", max_tokens=4096)
        base_url = llm_settings.resolve_http_base_url("deepseek")
        self.assertEqual(
            off, openai_http.request_identity(base_url=base_url, json_mode=True, thinking="off", max_tokens=4096)
        )
        self.assertEqual((off["max_tokens"], off["base_url"]), (4096, base_url))
        self.assertTrue(off["json_instruction"].startswith("sha256:"))
        for environment in HOSTILE_HTTP_ENVIRONMENTS:
            with self.subTest(environment=environment), mock.patch.dict(os.environ, environment):
                self.assertEqual(backend_request_identity("deepseek", thinking="off", max_tokens=4096), off)
        high = backend_request_identity("deepseek", thinking="high", max_tokens=65_536)
        self.assertNotEqual(high["params"], off["params"])
        self.assertEqual(high["max_tokens"], 65_536)
        self.assertNotIn("image_preparation", off)
        with_images = backend_request_identity("deepseek", thinking="off", max_tokens=4096, images=True)
        self.assertEqual(with_images["image_preparation"], backend_image_preparation("deepseek"))
        proxied = backend_request_identity(
            "deepseek", thinking="off", max_tokens=4096, base_url="https://proxy.example.invalid/v1"
        )
        self.assertEqual(proxied["base_url"], "https://proxy.example.invalid/v1")
        with mock.patch("cdm_ir.llm.backends.openai_http.JSON_INSTRUCTION", "另一段 JSON 说明"):
            changed = backend_request_identity("deepseek", thinking="off", max_tokens=4096)
            self.assertNotEqual(changed["json_instruction"], off["json_instruction"])
        self.assertIsNone(backend_request_identity("scripted", thinking="off", max_tokens=4096))
        self.assertEqual(backend_image_preparation("deepseek")["version"], 2)
        self.assertIsNone(backend_image_preparation("scripted"))

    def test_http_environment_changes_no_request(self) -> None:
        task = resolve_task()
        cases = make_cases(task)
        image = AssistImage("i1", render_digits_png("4821"))

        def requests() -> list[AssistRequest]:
            adapter = LLMProviderAdapter(FakeLLMProvider([]))
            return [AssistRunner(adapter).preview(task, cases)[0], AssistRunner(adapter).preview(task, cases, [image])[0]]

        clean = requests()
        self.assertEqual([(request.thinking, request.max_tokens) for request in clean], [("off", 4096)] * 2)
        for environment in HOSTILE_HTTP_ENVIRONMENTS:
            with self.subTest(environment=environment), mock.patch.dict(os.environ, environment):
                self.assertEqual(
                    [(request.request_hash, request.identity, request.timeout_s) for request in requests()],
                    [(request.request_hash, request.identity, request.timeout_s) for request in clean],
                )

    def test_prompt_hash_ignores_candidates_but_not_instructions_or_rules(self) -> None:
        self.assertEqual(prompt_frame_hash(resolve_task()), prompt_frame_hash(resolve_task()))
        changed = ClosedChoiceTask("drawing.candidate_resolve", "dcr-test-1", "另一段说明", task_label="候选消歧", thinking="off")
        self.assertNotEqual(prompt_frame_hash(resolve_task()), prompt_frame_hash(changed))

        class OtherRules(ClosedChoiceTask):
            rules_version = "ccr-test"
            thinking = "off"

        relabelled = OtherRules(
            "drawing.candidate_resolve", "dcr-test-1", "判断抗渗等级的取值位置；只能引用给出的证据。",
            task_label="候选消歧", enabled_by_default=True,
        )
        self.assertNotEqual(prompt_frame_hash(resolve_task()), prompt_frame_hash(relabelled))


class ReplayTests(AssistTestCase):
    def test_missing_replay_sample_fails_loudly(self) -> None:
        task = resolve_task()
        with tempfile.TemporaryDirectory() as tmp:
            provider = ReplayProvider(tmp)
            with self.assertRaises(ReplayMiss) as caught:
                AssistRunner(provider, config=ON).run(task, make_cases(task))
            expected = sample_path(tmp, task.task_id, provider.calls[0].request_hash)
        self.assertIsInstance(caught.exception, AssertionError)
        message = str(caught.exception)
        self.assertIn(provider.calls[0].request_hash.split(":", 1)[1], message)
        self.assertIn(f"no replay sample for {task.task_id} (prompt version {task.prompt_version})", message)
        self.assertIn(f"expected {expected}", message)
        self.assertIn("Re-record with CDM_IR_ASSIST_RECORD=1 and a live provider", message)

    def test_replay_identity_ignores_samples_of_other_models_and_prompt_versions(self) -> None:
        task, cases = replay_fixture_case()
        [path] = sorted((FIXTURE_DIR / task.task_id).glob("*.json"))
        sample = json.loads(path.read_text(encoding="utf-8"))
        stale = {**sample["request_identity"], "wire": "chat-completions/0"}
        others = [
            {"model": "deepseek-v4-pro", "request_identity": stale},
            {"prompt_version": "dcr-replay-0", "request_identity": stale},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / task.task_id
            folder.mkdir()
            (folder / path.name).write_text(json.dumps(sample), encoding="utf-8")
            for index, changes in enumerate(others, 5):
                other = {**sample, "request_hash": f"sha256:{index}" + "0" * 63, **changes}
                (folder / f"{index}{'0' * 63}.json").write_text(json.dumps(other), encoding="utf-8")
            outcome = AssistRunner(ReplayProvider(tmp), config=ON).run(task, cases)
            self.assertEqual(outcome.status, AssistStatus.COMPLETED)
            pro = ReplayProvider(tmp, model="deepseek-v4-pro").request_identity(
                task_id=task.task_id, prompt_version=task.prompt_version, thinking="off", max_tokens=4096, images=False
            )
            old = ReplayProvider(tmp).request_identity(
                task_id=task.task_id, prompt_version="dcr-replay-0", thinking="off", max_tokens=4096, images=False
            )
            with self.assertRaises(AssistHarnessError):
                ReplayProvider(tmp).request_identity(task_id=task.task_id, thinking="off", max_tokens=4096, images=False)
        self.assertEqual((pro, old), (stale, stale))

    def test_core_fixture_replays(self) -> None:
        task, cases = replay_fixture_case()
        [path] = sorted((FIXTURE_DIR / task.task_id).glob("*.json"))
        sample = json.loads(path.read_text(encoding="utf-8"))
        for environment in ({}, *HOSTILE_HTTP_ENVIRONMENTS):
            with self.subTest(environment=environment), mock.patch.dict(os.environ, environment):
                provider = ReplayProvider(FIXTURE_DIR)
                outcome = AssistRunner(provider, config=ON).run(task, cases)
                self.assertEqual(outcome.status, AssistStatus.COMPLETED)
                self.assertEqual(
                    states(outcome),
                    [("c1", "accepted", None), ("c2", "abstained", None), ("c3", "dropped", "value_not_verbatim")],
                )
                self.assertEqual(outcome.meta["model"], "deepseek-flash")
                self.assertEqual(sample["request_hash"], provider.calls[0].request_hash)
        self.assertEqual(sample["schema_version"], "1.2.0")
        self.assertEqual(sample["call"], {"thinking": "off", "max_tokens": 4096})
        self.assertNotIn("api_key", path.read_text(encoding="utf-8"))
        self.assertNotIn("Bearer", path.read_text(encoding="utf-8"))

    def test_core_fixture_matches_the_live_wire(self) -> None:
        # Fails when the backend's wire changes: re-record with record_core_fixture().
        task, cases = replay_fixture_case()
        [path] = sorted((FIXTURE_DIR / task.task_id).glob("*.json"))
        sample = json.loads(path.read_text(encoding="utf-8"))
        live = AssistRunner(LLMProviderAdapter(FakeLLMProvider([]))).preview(task, cases)[0]
        self.assertEqual(sample["request_identity"], live.identity)
        self.assertEqual(sample["request_hash"], live.request_hash)

    def test_replay_reads_the_identity_from_the_samples(self) -> None:
        task, cases = replay_fixture_case()
        with mock.patch("cdm_ir.llm.backends.openai_http.WIRE_VERSION", "chat-completions/99"):
            self.assertNotEqual(
                AssistRunner(LLMProviderAdapter(FakeLLMProvider([]))).preview(task, cases)[0].identity["wire"],
                "chat-completions/1",
            )
            outcome = AssistRunner(ReplayProvider(FIXTURE_DIR), config=ON).run(task, cases)
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        high = ClosedChoiceTask(
            task.task_id, task.prompt_version, task.instructions,
            task_label=task.task_label, enabled_by_default=True, thinking="high",
        )
        with self.assertRaises(ReplayMiss):
            AssistRunner(ReplayProvider(FIXTURE_DIR), config=ON).run(high, cases, AssistBudget(timeout_s=300))

    def test_samples_that_disagree_on_the_identity_fail_loudly(self) -> None:
        task, cases = replay_fixture_case()
        [path] = sorted((FIXTURE_DIR / task.task_id).glob("*.json"))
        sample = json.loads(path.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / task.task_id
            folder.mkdir()
            (folder / path.name).write_text(json.dumps(sample), encoding="utf-8")
            other = {**sample, "request_hash": "sha256:" + "1" * 64}
            other["request_identity"] = {**sample["request_identity"], "wire": "chat-completions/0"}
            (folder / ("1" * 64 + ".json")).write_text(json.dumps(other), encoding="utf-8")
            with self.assertRaises(AssistHarnessError) as caught:
                AssistRunner(ReplayProvider(tmp), config=ON).run(task, cases)
        self.assertIn("disagree on the request identity", str(caught.exception))

    def test_replay_identity_ignores_samples_of_other_calls_backends_and_image_use(self) -> None:
        task, _ = replay_fixture_case()
        [path] = sorted((FIXTURE_DIR / task.task_id).glob("*.json"))
        sample = json.loads(path.read_text(encoding="utf-8"))
        identity = sample["request_identity"]
        others = [
            {"call": {"thinking": "high", "max_tokens": 65536}, "request_identity": {**identity, "max_tokens": 65536}},
            {"backend": "scripted", "request_identity": None},
            {"image_sha256": ["sha256:" + "2" * 64], "request_identity": {**identity, "image_preparation": {"v": 1}}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / task.task_id
            folder.mkdir()
            (folder / path.name).write_text(json.dumps(sample), encoding="utf-8")
            for index, changes in enumerate(others, 3):
                other = {**sample, "request_hash": f"sha256:{index}" + "0" * 63, **changes}
                (folder / f"{index}{'0' * 63}.json").write_text(json.dumps(other), encoding="utf-8")
            replay = ReplayProvider(tmp)
            off = replay.request_identity(task_id=task.task_id, thinking="off", max_tokens=4096, images=False)
            high = replay.request_identity(task_id=task.task_id, thinking="high", max_tokens=65536, images=False)
            seen = replay.request_identity(task_id=task.task_id, thinking="off", max_tokens=4096, images=True)
            scripted = ReplayProvider(tmp, backend="scripted").request_identity(
                task_id=task.task_id, thinking="off", max_tokens=4096, images=False
            )
        self.assertEqual((off, high["max_tokens"], seen["image_preparation"], scripted), (identity, 65536, {"v": 1}, None))

    def test_recording_then_replaying_gives_the_same_outcome(self) -> None:
        task = resolve_task()
        cases = make_cases(task, 2)
        with tempfile.TemporaryDirectory() as tmp:
            recorder = RecordingProvider(
                ScriptedProvider(accept_all, model="deepseek-flash", backend="deepseek", identity=deepseek_identity),
                tmp,
                note="test",
            )
            recorded = AssistRunner(recorder, config=ON).run(task, cases)
            with mock.patch.dict(os.environ, {"CDM_IR_LLM_HTTP_THINKING": "bogus"}):
                replayed = AssistRunner(ReplayProvider(tmp), config=ON).run(task, cases)
            path = sample_path(tmp, task.task_id, recorder.inner.calls[0].request_hash)
            sample = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(recorded.status, AssistStatus.COMPLETED)
        self.assertEqual(recorded.items, replayed.items)
        self.assertEqual(sample["record_type"], "AssistReplaySample")
        self.assertEqual(sample["prompt_version"], "dcr-test-1")
        self.assertEqual(sample["request_identity"], recorder.inner.calls[0].identity)
        self.assertEqual(sample["request_identity"]["max_tokens"], 4096)
        self.assertEqual((sample["call"], sample["reasoning_effort"]), ({"thinking": "off", "max_tokens": 4096}, "none"))

    def test_samples_of_several_levels_and_a_live_base_url_replay(self) -> None:
        cases = make_cases(resolve_task(), 2)
        remote = FakeLLMProvider([answer_prompt, answer_prompt])
        remote.base_url = "https://api.deepseek.com"
        with tempfile.TemporaryDirectory() as tmp:
            recorder = RecordingProvider(LLMProviderAdapter(remote), tmp)
            recorded = [
                AssistRunner(recorder, config=ON).run(resolve_task(thinking=level), cases, AssistBudget(timeout_s=900))
                for level in ("off", "high")
            ]
            replay = ReplayProvider(tmp)
            replayed = [
                AssistRunner(replay, config=ON).run(resolve_task(thinking=level), cases, AssistBudget(timeout_s=900))
                for level in ("off", "high")
            ]
            samples = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(Path(tmp).rglob("*.json"))]
        self.assertEqual([outcome.status for outcome in recorded], [AssistStatus.COMPLETED] * 2)
        self.assertEqual([outcome.items for outcome in replayed], [outcome.items for outcome in recorded])
        self.assertEqual(
            sorted((sample["call"]["thinking"], sample["reasoning_effort"]) for sample in samples),
            [("high", "high"), ("off", "none")],
        )
        self.assertIsNone(replay.base_url)

    def test_replay_rejects_a_sample_of_another_request(self) -> None:
        task = resolve_task()
        cases = make_cases(task, 1)
        with tempfile.TemporaryDirectory() as tmp:
            recorder = RecordingProvider(ScriptedProvider(accept_all, model="deepseek-flash", backend="deepseek", identity=deepseek_identity), tmp)
            AssistRunner(recorder, config=ON).run(task, cases)
            path = sample_path(tmp, task.task_id, recorder.inner.calls[0].request_hash)
            original = json.loads(path.read_text(encoding="utf-8"))
            for field, value in (("request_hash", "sha256:" + "0" * 64), ("task", "plan.image_transcribe")):
                with self.subTest(field=field):
                    path.write_text(json.dumps({**original, field: value}), encoding="utf-8")
                    with self.assertRaises(ReplayMiss):
                        AssistRunner(ReplayProvider(tmp), config=ON).run(task, cases)

    def test_replay_provider_factory_follows_the_record_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsInstance(replay_provider(tmp, environ={}), ReplayProvider)
            live = ScriptedProvider([])
            recorder = replay_provider(tmp, live=lambda: live, environ={"CDM_IR_ASSIST_RECORD": "1"})
            self.assertIsInstance(recorder, RecordingProvider)
            self.assertIs(recorder.inner, live)
            with self.assertRaises(RuntimeError):
                replay_provider(tmp, environ={"CDM_IR_ASSIST_RECORD": "1"})
            remote = FakeLLMProvider([])
            remote.base_url = "https://proxy.example.invalid/v1"
            adapter = LLMProviderAdapter(remote)
            replaying = replay_provider(tmp, live=lambda: adapter, environ={})
            self.assertIsInstance(replaying, ReplayProvider)
            self.assertEqual(
                (replaying.backend, replaying.model, replaying.base_url, replaying.request_params),
                (adapter.backend, adapter.model, adapter.base_url, adapter.request_params),
            )

    def test_scripted_provider_exhaustion_propagates(self) -> None:
        task = resolve_task(max_cases_per_call=1)
        provider = ScriptedProvider([{"task": task.task_id, "decisions": [good("c1")]}])
        with self.assertRaises(ScriptExhausted):
            AssistRunner(provider, config=ON).run(task, make_cases(task, 2), AssistBudget(max_calls=2))


class AuditTests(AssistTestCase):
    def test_call_and_run_records(self) -> None:
        task = resolve_task()
        answer = {"task": task.task_id, "decisions": [good("c1"), {**good("c2"), "option_id": "o9"}]}
        context = AssistCallContext("project:demo", "session:1", "action-7", "assist.resolve")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "assist" / "calls.jsonl"
            audit = AssistAuditLog(path)
            runner = AssistRunner(ScriptedProvider([answer, answer]), config=ON, audit=audit, context=context)
            outcome = runner.run(task, make_cases(task, 2))
            runner.run(task, make_cases(task, 2), context=AssistCallContext(action_id="action-8"))
            text = path.read_text(encoding="utf-8")
            records = audit.read()
        call, run, _, second_run = records
        self.assertEqual([record["record_type"] for record in records], ["AssistCall", "AssistRun", "AssistCall", "AssistRun"])
        for key in (
            "schema_version", "call_id", "at", "project_ref", "session_ref", "action_id", "capability_id", "task",
            "prompt_version", "rules_version", "backend", "model", "request_hash", "cache", "latency_ms", "usage",
            "finish_reason", "status", "cases", "accepted", "abstained", "dropped", "image_sha256",
            "timeout_s", "thinking", "max_tokens",
        ):
            self.assertIn(key, call)
        self.assertEqual(call["call_id"], outcome.meta["call_ref"])
        self.assertEqual((call["cache"], call["status"], call["cases"], call["accepted"]), ("miss", "completed", 2, 1))
        self.assertEqual((call["rules_version"], run["rules_version"]), ("ccr-4", "ccr-4"))
        self.assertEqual(call["dropped"], [{"case_id": "c2", "reason": "option_not_in_closed_set"}])
        self.assertEqual(run["counts"]["dropped"], 1)
        self.assertEqual([item["state"] for item in run["items"]], ["accepted", "dropped"])
        self.assertEqual((second_run["action_id"], second_run["project_ref"]), ("action-8", "project:demo"))
        self.assertNotIn("抗渗等级", text)
        self.assertNotIn(task.instructions, text)

    def test_secrets_never_reach_the_audit(self) -> None:
        task = resolve_task()
        error = AssistProviderError("unavailable", "auth failed: Bearer sk-abcdefghijklmnop1234 and key SECRET-XYZ")
        with tempfile.TemporaryDirectory() as tmp:
            audit = AssistAuditLog(Path(tmp) / "calls.jsonl", redactor=lambda text: text.replace("SECRET-XYZ", "***"))
            outcome = AssistRunner(ScriptedProvider([error]), config=ON, audit=audit).run(task, make_cases(task))
            text = audit.path.read_text(encoding="utf-8")
        self.assertEqual(outcome.status, AssistStatus.UNAVAILABLE)
        for secret in ("sk-abcdefghijklmnop1234", "SECRET-XYZ"):
            self.assertNotIn(secret, text)
            self.assertNotIn(secret, json.dumps(outcome.meta))

    def test_credentials_never_reach_a_record_or_a_trace(self) -> None:
        notes = [
            "Authorization: Basic dXNlcjpwYXNzd29yZA==",
            '{"authorization": "Token tok-0123456789"}',
            "{'api_key': 'plainkey0123'}",
            "x-api-key: plainkey0123",
            "DEEPSEEK_API_KEY=plainkey0123 rejected",
            "https://user:pw0123@llm.example/v1?key=plainkey0123",
            "access_token=acc0123&scope=read",
            "password: pass0123",
        ]
        nested = {
            "error": {"headers": {"Authorization": "Bearer hdr0123456789"}, "X-Api-Key": "plainkey0123", "code": 401},
            "Cookie": "session=ck0123",
        }
        with tempfile.TemporaryDirectory() as tmp:
            audit = AssistAuditLog(Path(tmp) / "calls.jsonl")
            audit.append({"record_type": "x", "notes": notes, **nested})
            trace = audit.write_trace("sha256:abc", {"prompt": "p", "response": "r", "notes": notes, **nested})
            text = audit.path.read_text(encoding="utf-8") + trace.read_text(encoding="utf-8")
            [record] = audit.read()
            traced = json.loads(trace.read_text(encoding="utf-8"))
        for secret in (
            "dXNlcjpwYXNzd29yZA", "tok-0123456789", "plainkey0123", "pw0123", "hdr0123456789", "ck0123", "acc0123",
            "pass0123",
        ):
            self.assertNotIn(secret, text)
        for body in (record, traced):
            self.assertEqual(body["error"], {"code": 401})
            self.assertNotIn("Cookie", body)
        self.assertEqual(record["notes"][4], "DEEPSEEK_API_KEY=*** rejected")
        self.assertEqual((traced["prompt"], traced["response"]), ("p", "r"))

    def test_settings_named_like_keys_are_not_mistaken_for_them(self) -> None:
        text = "max_tokens=4096 reasoning_tokens: 12 api_key_env: CDM_IR_LLM_API_KEY; authorization header missing"
        self.assertEqual(scrub_secrets(text), text)

    def test_record_keys_and_glued_keys_are_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            audit = AssistAuditLog(Path(tmp) / "calls.jsonl")
            audit.append({"record_type": "x", "sk-abcdefghijklmnop": "value", "note": "keysk-abcdefghijklmnop1234"})
            text = audit.path.read_text(encoding="utf-8")
        self.assertNotIn("abcdefghijklmnop", text)
        self.assertIn("sk-***", text)

    def test_error_text_is_redacted_before_it_is_truncated(self) -> None:
        task = resolve_task()
        key = "sk-0123456789abcdefghijkl"
        message = "x" * 393 + " " + key + " trailing"
        for with_audit in (True, False):
            with self.subTest(with_audit=with_audit), tempfile.TemporaryDirectory() as tmp:
                audit = AssistAuditLog(Path(tmp) / "calls.jsonl") if with_audit else None
                outcome = AssistRunner(ScriptedProvider([AssistProviderError("unavailable", message)]), config=ON, audit=audit).run(task, make_cases(task))
                rendered = json.dumps(outcome.meta) + (audit.path.read_text(encoding="utf-8") if audit else "")
                self.assertNotIn("sk-0", rendered)
                self.assertTrue(all(len(error) <= 420 for error in outcome.meta["errors"]))

    def test_model_output_stays_out_of_audit_and_meta(self) -> None:
        task = resolve_task()
        long_note = {**good("c1"), "note": "抗渗等级P8 MODEL-SAYS " * 10}
        stray = {**good("c-MODEL-ID"), "case_id": "c-MODEL-ID"}
        rows = [
            ScriptedProvider([{"task": task.task_id, "decisions": [long_note]}]),
            ScriptedProvider([{"task": task.task_id, "decisions": [good("c1"), stray]}]),
            LLMProviderAdapter(FakeLLMProvider([HttpBackendError("schema_mismatch", "at decisions/0/note: '抗渗等级P8 MODEL-SAYS' is too long")])),
            LLMProviderAdapter(FakeLLMProvider([HttpBackendError("invalid_json", "Expecting value: 'MODEL-SAYS 抗渗等级P8'")])),
        ]
        for provider in rows:
            with self.subTest(provider=type(provider).__name__), tempfile.TemporaryDirectory() as tmp:
                audit = AssistAuditLog(Path(tmp) / "calls.jsonl")
                outcome = AssistRunner(provider, config=ON, audit=audit).run(task, make_cases(task))
                rendered = audit.path.read_text(encoding="utf-8") + json.dumps(outcome.meta, ensure_ascii=False)
                self.assertNotIn("MODEL-SAYS", rendered)
                self.assertNotIn("MODEL-ID", rendered)
                self.assertNotIn("抗渗等级", rendered)
        schema = AssistRunner(ScriptedProvider([{"task": task.task_id, "decisions": [long_note]}]), config=ON).run(task, make_cases(task))
        self.assertEqual(schema.meta["errors"], ["batch 1: schema mismatch: maxLength at decisions/0/note"])

    def test_trace_only_when_switched_on(self) -> None:
        task = resolve_task()
        with tempfile.TemporaryDirectory() as tmp:
            audit = AssistAuditLog(Path(tmp) / "assist" / "calls.jsonl")
            AssistRunner(ScriptedProvider(accept_all), config=ON, audit=audit).run(task, make_cases(task))
            self.assertFalse(audit.trace_dir.exists())
            outcome = AssistRunner(ScriptedProvider(accept_all), config=on(trace=True), audit=audit).run(task, make_cases(task))
            [trace] = list(audit.trace_dir.glob("*.json"))
            payload = json.loads(trace.read_text(encoding="utf-8"))
        self.assertEqual(trace.stem, outcome.meta["request_hashes"][0].split(":", 1)[1])
        self.assertIn("抗渗等级", payload["prompt"])
        self.assertIn("decisions", payload["response"])


class SwitchTests(AssistTestCase):
    def test_switch_layers(self) -> None:
        offline = ScriptedProvider(accept_all)
        online = LiveScriptedProvider(accept_all)
        task = resolve_task()
        default_off = resolve_task(enabled_by_default=False)
        rows = [
            (on(real_llm_disabled=True), online, task, "disabled", "real_llm_disabled"),
            (on(real_llm_disabled=True), offline, task, "completed", None),
            (AssistConfig(real_llm_disabled=True), online, task, "disabled", "real_llm_disabled"),
            (AssistConfig(), offline, task, "disabled", "assist_off"),
            (AssistConfig(project_error="bad json"), offline, task, "disabled", "assist_off"),
            (AssistConfig(True), offline, task, "disabled", "project_disabled"),
            (AssistConfig(True, project=ProjectAssistSettings()), offline, task, "disabled", "project_disabled"),
            (AssistConfig(True, project=ProjectAssistSettings(enabled=False)), offline, task, "disabled", "project_disabled"),
            (AssistConfig(True, project_error="bad json"), offline, task, "disabled", "project_settings_invalid"),
            (AssistConfig(True, project=ProjectAssistSettings(enabled=False)), offline, default_off, "disabled", "project_disabled"),
            (on(project=ProjectAssistSettings(enabled=True, tasks={task.task_id: False})), offline, task, "disabled", "task_disabled"),
            (ON, offline, default_off, "disabled", "task_disabled"),
            (on(project=ProjectAssistSettings(enabled=True, tasks={task.task_id: True})), offline, default_off, "completed", None),
            (ON, online, task, "completed", None),
        ]
        for config, provider, run_task, status, reason in rows:
            with self.subTest(config=config, offline=is_offline_provider(provider), task_default=run_task.enabled_by_default):
                outcome = AssistRunner(provider, config=config).run(run_task, make_cases(run_task))
                self.assertEqual((str(outcome.status), outcome.meta["reason"]), (status, reason))

    def test_switches_come_before_the_provider_check(self) -> None:
        task = resolve_task()
        outcome = AssistRunner(None, config=AssistConfig()).run(task, make_cases(task))
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.DISABLED, "assist_off"))
        outcome = AssistRunner(None, config=AssistConfig(True)).run(task, make_cases(task))
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.DISABLED, "project_disabled"))

    def test_assist_is_opt_in_per_project(self) -> None:
        task = resolve_task()
        switch = {"CDM_IR_ASSIST": "1"}
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "settings" / "project.json"
            no_block = Path(tmp) / "project.json"
            no_block.write_text(json.dumps({"name": "demo"}), encoding="utf-8")
            configs = {
                "global switch only": resolve_assist_config(switch),
                "settings file missing": resolve_assist_config(switch, project_settings_path=missing),
                "no assist block": resolve_assist_config(switch, project_settings_path=no_block),
                "empty block": resolve_assist_config(switch, project_block={}),
                "enabled false": resolve_assist_config(switch, project_block={"enabled": False}),
            }
            for name, config in configs.items():
                with self.subTest(name):
                    provider = ScriptedProvider(accept_all)
                    outcome = AssistRunner(provider, config=config).run(task, make_cases(task))
                    self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.DISABLED, "project_disabled"))
                    self.assertEqual(provider.calls, [])
        opted_in = resolve_assist_config(switch, project_block={"enabled": True})
        self.assertEqual(AssistRunner(ScriptedProvider(accept_all), config=opted_in).run(task, make_cases(task)).status, AssistStatus.COMPLETED)
        global_off = resolve_assist_config({}, project_block={"enabled": True})
        self.assertEqual(AssistRunner(ScriptedProvider(accept_all), config=global_off).run(task, make_cases(task)).meta["reason"], "assist_off")

    def test_runner_without_a_config_runs_only_offline_providers(self) -> None:
        task = resolve_task()
        online = LiveScriptedProvider(accept_all)
        for environ in ({}, {"CDM_IR_ASSIST": "1"}):
            with self.subTest(environ=environ), mock.patch.dict(os.environ, environ):
                outcome = AssistRunner(online).run(task, make_cases(task))
                self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.DISABLED, "config_missing"))
        self.assertEqual(online.calls, [])
        adapter = LLMProviderAdapter(FakeLLMProvider([answer_prompt]))
        self.assertEqual(AssistRunner(adapter).run(task, make_cases(task)).meta["reason"], "config_missing")
        with mock.patch.dict(os.environ, {"CDM_IR_ASSIST": "off"}):
            offline = AssistRunner(ScriptedProvider(accept_all)).run(task, make_cases(task))
        self.assertEqual(offline.status, AssistStatus.COMPLETED)
        self.assertEqual(AssistConfig.offline_default().disabled_reason(task.task_id, enabled_by_default=True), None)

    def test_only_the_shipped_offline_providers_are_offline(self) -> None:
        class ClaimsOffline:
            offline = True
            backend, model = "replay", "replay"

            def complete(self, request: AssistRequest) -> ProviderReply:
                return ProviderReply(json.dumps(accept_all(request)))

        patched = ScriptedProvider(accept_all)
        patched.complete = lambda request: ProviderReply(json.dumps(accept_all(request)))  # type: ignore[method-assign]
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(is_offline_provider(ScriptedProvider(accept_all)))
            self.assertTrue(is_offline_provider(ReplayProvider(FIXTURE_DIR)))
            self.assertTrue(is_offline_provider(RecordingProvider(ScriptedProvider(accept_all), Path(tmp))))
            for provider in (
                LiveScriptedProvider(accept_all),
                RecordingProvider(LiveScriptedProvider(accept_all), Path(tmp)),
                ClaimsOffline(),
                patched,
                LLMProviderAdapter(FakeLLMProvider([answer_prompt])),
                None,
            ):
                with self.subTest(provider=type(provider).__name__):
                    self.assertFalse(is_offline_provider(provider))
        task = resolve_task()
        outcome = AssistRunner(ClaimsOffline()).run(task, make_cases(task))
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.DISABLED, "config_missing"))

    def test_settings_that_cannot_be_read_disable_assist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "project.json"
            path.write_text("[" * 200_000, encoding="utf-8")
            config = resolve_assist_config({"CDM_IR_ASSIST": "1"}, project_settings_path=path)
            self.assertTrue(config.project_error.startswith("RecursionError"))
            self.assertLessEqual(len(config.project_error), 200)
            self.assertEqual(str(config.disabled_reason("t.x", enabled_by_default=True)), "project_settings_invalid")
            path.write_bytes(b"\xff\xfe\x00bad")
            self.assertIsNotNone(resolve_assist_config({"CDM_IR_ASSIST": "1"}, project_settings_path=path).project_error)

    def test_backend_kill_switch_reported_as_disabled(self) -> None:
        task = resolve_task()
        adapter = LLMProviderAdapter(FakeLLMProvider([HttpBackendError("disabled", "real LLM HTTP execution is disabled")]))
        outcome = AssistRunner(adapter, config=ON).run(task, make_cases(task))
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.DISABLED, "real_llm_disabled"))

    def test_resolve_config(self) -> None:
        config = resolve_assist_config(
            {"CDM_IR_ASSIST": "on", "CDM_IR_REAL_LLM_DISABLED": "0", "CDM_IR_ASSIST_MAX_CONCURRENCY": "99", "CDM_IR_ASSIST_TRACE": "1"},
            project_block={"enabled": True, "tasks": {"drawing.candidate_resolve": True}, "vision": True, "max_calls_per_session": 5},
        )
        self.assertEqual((config.assist_enabled, config.real_llm_disabled, config.max_concurrency, config.trace), (True, False, 16, True))
        self.assertEqual((config.project.vision, config.new_session_quota().max_tool_calls), (True, 5))
        self.assertTrue(config.task_enabled("drawing.candidate_resolve", enabled_by_default=False))
        default = resolve_assist_config({})
        self.assertEqual((default.assist_enabled, default.real_llm_disabled, default.max_concurrency), (False, False, 5))
        self.assertEqual(default.new_session_quota().max_tool_calls, 12)
        self.assertTrue(resolve_assist_config({"CDM_IR_REAL_LLM_DISABLED": "1"}).real_llm_disabled)
        typo = resolve_assist_config({"CDM_IR_ASSIST": "1"}, project_block={"enable": True})
        self.assertIsNotNone(typo.project_error)
        self.assertEqual(str(typo.disabled_reason("t.x", enabled_by_default=True)), "project_settings_invalid")

    def test_project_settings_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings" / "project.json"
            self.assertEqual(read_project_assist_block(path), {})
            path.parent.mkdir()
            path.write_text(json.dumps({"name": "demo", "assist": {"enabled": True, "vision": False}}), encoding="utf-8")
            config = resolve_assist_config({"CDM_IR_ASSIST": "1"}, project_settings_path=path)
            self.assertEqual((config.project.enabled, config.project.vision, config.project_error), (True, False, None))
            path.write_text("{not json", encoding="utf-8")
            broken = resolve_assist_config({"CDM_IR_ASSIST": "1"}, project_settings_path=path)
            self.assertIsNotNone(broken.project_error)


class RegistryTests(AssistTestCase):
    def test_registration_is_explicit(self) -> None:
        self.assertEqual(len(AssistRegistry()), 0)
        registry = AssistRegistry()
        task = LevelAliasTask()
        entry = registry.register(task, enabled_by_default=False, scope="project", routes=("extract.level_alias",))
        self.assertIs(registry.get("structure.level_alias"), entry)
        self.assertIs(registry.route("extract.level_alias"), entry)
        self.assertIn("structure.level_alias", registry)
        self.assertEqual(registry.task_ids(), ("structure.level_alias",))
        self.assertEqual(len(AssistRegistry()), 0)
        with self.assertRaises(ValueError):
            registry.register(task)
        with self.assertRaises(ValueError):
            registry.register(resolve_task(), routes=("extract.level_alias",))
        self.assertNotIn("drawing.candidate_resolve", registry)
        self.assertFalse(registry.enabled_by_default(task))
        registry.register(task, enabled_by_default=True, replace=True)
        self.assertTrue(registry.enabled_by_default(task))
        self.assertIsNone(registry.route("extract.level_alias"))
        with self.assertRaises(KeyError):
            registry.get("plan.image_transcribe")

    def test_unknown_task_ids_in_project_settings_are_warned(self) -> None:
        task = resolve_task()
        registry = AssistRegistry()
        registry.register(task, enabled_by_default=True)
        tasks = {task.task_id: True, "drawing.candidat_resolve": True, "x" * 100: False}
        config = on(project=ProjectAssistSettings(enabled=True, tasks=tasks))
        outcome = AssistRunner(ScriptedProvider(accept_all), config=config, registry=registry).run(task, make_cases(task))
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        [warning] = outcome.meta["warnings"]
        self.assertTrue(warning.startswith("project assist settings name unknown task ids: 'drawing.candidat_resolve'"))
        self.assertIn(repr("x" * 64), warning)
        plain_run = AssistRunner(ScriptedProvider(accept_all), config=config).run(task, make_cases(task))
        self.assertEqual(plain_run.meta.get("warnings", []), [])

    def test_registry_flag_drives_the_gate(self) -> None:
        task = resolve_task(enabled_by_default=False)
        registry = AssistRegistry()
        registry.register(task, enabled_by_default=True)
        on_run = AssistRunner(ScriptedProvider(accept_all), config=ON, registry=registry).run(task, make_cases(task))
        off = AssistRunner(ScriptedProvider(accept_all), config=ON).run(task, make_cases(task))
        self.assertEqual((on_run.status, off.status), (AssistStatus.COMPLETED, AssistStatus.DISABLED))

    def test_unregistered_tasks_are_disabled_when_a_registry_is_given(self) -> None:
        task = resolve_task(enabled_by_default=True)
        registry = AssistRegistry()
        registry.register(LevelAliasTask(), enabled_by_default=True)
        forced = on(project=ProjectAssistSettings(enabled=True, tasks={task.task_id: True}))
        for config in (ON, forced):
            with self.subTest(project_tasks=config.project.tasks):
                outcome = AssistRunner(ScriptedProvider(accept_all), config=config, registry=registry).run(task, make_cases(task))
                self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.DISABLED, "task_disabled"))
        registry.register(resolve_task(prompt_version="dcr-test-0"), enabled_by_default=True)
        stale = AssistRunner(ScriptedProvider(accept_all), config=ON, registry=registry).run(task, make_cases(task))
        self.assertEqual((stale.status, stale.meta["reason"]), (AssistStatus.DISABLED, "task_disabled"))
        self.assertFalse(registry.is_registered(task))
        self.assertIsNone(registry.entry_for(task))
        self.assertFalse(registry.enabled_by_default(task))

    def test_invalid_tasks_are_rejected(self) -> None:
        class BadId(LevelAliasTask):
            task_id = "LevelAlias"

        class BadSchema(LevelAliasTask):
            answer_schema = {"type": "nope"}

        class BadExample(LevelAliasTask):
            answer_example = {"groups": "m1"}

        class CoordinateExample(LevelAliasTask):
            answer_schema = {"type": "object"}
            answer_example = {"groups": [], "center": [1, 2]}

        class NoInstructions(LevelAliasTask):
            instructions = " "

        class BadRulesVersion(LevelAliasTask):
            rules_version = "rules 2"

        for task_class in (BadId, BadSchema, BadExample, CoordinateExample, NoInstructions, BadRulesVersion):
            with self.subTest(task_class.__name__):
                with self.assertRaises(AssistRequestError):
                    AssistRegistry().register(task_class())
                with self.assertRaises(AssistRequestError):
                    AssistRunner(ScriptedProvider([]), config=ON).run(task_class(), level_candidates())


TRANSCRIBE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["kind", "rows", "free_text", "illegible"],
    "properties": {
        "kind": {"type": "string"},
        "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
        "free_text": {"type": "array", "items": {"type": "string"}},
        "illegible": {"type": "boolean"},
    },
}


class TranscribeTask(SchemaTask):
    task_id = "plan.image_transcribe"
    prompt_version = "pit-test-1"
    thinking = "off"
    instructions = "把图片里的文字逐格转写；看不清就标 illegible。"
    answer_schema = TRANSCRIBE_SCHEMA
    enabled_by_default = True

    def verify(self, answer, candidates):
        checks = Checks("i1")
        checks.run(CheckName.ENUM, check_enum(answer["kind"], {"table", "drawing", "photo", "logo", "other"}))
        return [checks.result(payload={"kind": answer["kind"], "rows": answer["rows"]}, evidence_refs=[candidates.refs["i1"]])]


TRANSCRIPT = {"kind": "table", "rows": [["混凝土", "C30"]], "free_text": [], "illegible": False}


class ClaimWatch(VisionSelfCheck):
    """Tells when a run finds another one probing (``claim`` hands it that probe's event)."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.waiting = threading.Event()

    def claim(self, backend: str, model: str) -> bool | threading.Event | None:
        claimed = super().claim(backend, model)
        if isinstance(claimed, threading.Event):
            self.waiting.set()
        return claimed


class CountingQuota(SessionQuota):
    """A session quota that counts the requests reserved for."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.reserves = 0

    def reserve(self, seconds: float, *, min_seconds: float = 0.0) -> float | None:
        self.reserves += 1
        return super().reserve(seconds, min_seconds=min_seconds)


class VisionTests(AssistTestCase):
    def setUp(self) -> None:
        self.image = AssistImage("i1", render_digits_png("1357"))
        self.candidates = AssistCandidates({"images": [{"image_id": "i1"}]}, {"i1": "plan-image:" + self.image.sha256})

    def vision_provider(self, probe_answer: Any, *, model: str = "deepseek-flash") -> ScriptedProvider:
        def script(request: AssistRequest):
            if request.task_id == VISION_PROBE_TASK_ID:
                return probe_answer
            return TRANSCRIPT

        provider = LiveScriptedProvider(script, model=model, backend="deepseek")
        return provider

    def run_twice(self, provider, check, **kwargs):
        runner = AssistRunner(provider, config=VISION_ON, vision_check=check, **kwargs)
        return [runner.run(TranscribeTask(), self.candidates, images=[self.image]) for _ in range(2)]

    def held_probe(self, *answers: Any) -> tuple[LiveScriptedProvider, threading.Event, threading.Event]:
        """A provider whose probes answer ``answers`` in turn; the first is sent (``probing``)
        and answers once ``release`` is set."""

        probing, release = threading.Event(), threading.Event()
        pending = list(answers)

        def script(request: AssistRequest):
            if request.task_id != VISION_PROBE_TASK_ID:
                return TRANSCRIPT
            if len(pending) == len(answers):
                probing.set()
                release.wait(5)
            return pending.pop(0)

        provider = LiveScriptedProvider(script, model="deepseek-flash", backend="deepseek")
        return provider, probing, release

    def start_run(self, runner: AssistRunner, budget: AssistBudget, outcomes: dict[str, Any], name: str) -> threading.Thread:
        def run() -> None:
            outcomes[name] = runner.run(TranscribeTask(), self.candidates, budget, images=[self.image])

        thread = threading.Thread(target=run)
        thread.start()
        return thread

    def test_claim_names_the_one_run_that_probes(self) -> None:
        check = VisionSelfCheck(digits=lambda: "4821")
        self.assertIsNone(check.claim("deepseek", "deepseek-flash"))
        probing = check.claim("deepseek", "deepseek-flash")
        self.assertIsInstance(probing, threading.Event)
        self.assertIsNone(check.claim("deepseek", "deepseek-pro"))
        self.assertFalse(probing.is_set())
        check.release("deepseek", "deepseek-flash")
        self.assertTrue(probing.is_set())
        provider = self.vision_provider({"digits": "4821"})
        AssistRunner(provider, config=VISION_ON, vision_check=check).run(TranscribeTask(), self.candidates, images=[self.image])
        self.assertEqual(len(provider.calls), 2)
        self.assertIs(check.claim("deepseek", "deepseek-flash"), True)  # known by now: nobody probes again

    def test_concurrent_first_runs_send_one_probe(self) -> None:
        provider, probing, release = self.held_probe({"digits": "4821"})
        check = ClaimWatch(digits=lambda: "4821")
        quotas = {"first": CountingQuota(max_seconds=1000), "second": CountingQuota(max_seconds=1000)}
        outcomes: dict[str, Any] = {}
        with tempfile.TemporaryDirectory() as tmp:
            audit = AssistAuditLog(Path(tmp) / "calls.jsonl")
            runner = AssistRunner(provider, config=VISION_ON, vision_check=check, audit=audit)
            threads = [self.start_run(runner, AssistBudget(timeout_s=30, session=quotas["first"]), outcomes, "first")]
            try:
                self.assertTrue(probing.wait(5))
                threads.append(self.start_run(runner, AssistBudget(timeout_s=30, session=quotas["second"]), outcomes, "second"))
                self.assertTrue(check.waiting.wait(5))
            finally:
                release.set()
                for thread in threads:
                    thread.join(5)
            records = audit.read()
        self.assertEqual({name: outcome.status for name, outcome in outcomes.items()}, dict.fromkeys(quotas, AssistStatus.COMPLETED))
        self.assertEqual([request.task_id for request in provider.calls], [VISION_PROBE_TASK_ID] + ["plan.image_transcribe"] * 2)
        self.assertEqual([record["passed"] for record in records if record["record_type"] == "AssistVisionCheck"], [True])
        self.assertEqual({name: quota.reserves for name, quota in quotas.items()}, {"first": 2, "second": 1})

    def test_a_run_waiting_for_another_runs_probe_minds_its_own_budget(self) -> None:
        provider, probing, release = self.held_probe({"digits": "4821"})
        check = ClaimWatch(digits=lambda: "4821")
        runner = AssistRunner(provider, config=VISION_ON, vision_check=check)
        stop, quota = threading.Event(), CountingQuota(max_seconds=1000)
        outcomes: dict[str, Any] = {}
        threads = [self.start_run(runner, AssistBudget(timeout_s=30), outcomes, "first")]
        try:
            self.assertTrue(probing.wait(5))
            for name, budget in (
                ("deadline", AssistBudget(timeout_s=0.4, min_call_s=0.05, session=quota)),
                ("stopped", AssistBudget(timeout_s=30, stop=stop.is_set, session=quota)),
            ):
                check.waiting.clear()
                waiter = self.start_run(runner, budget, outcomes, name)
                threads.append(waiter)
                self.assertTrue(check.waiting.wait(5))
                if name == "stopped":
                    stop.set()
                waiter.join(5)
                self.assertFalse(waiter.is_alive())
            sent_meanwhile = [request.task_id for request in provider.calls]
        finally:
            release.set()
            for thread in threads:
                thread.join(5)
        for name in ("deadline", "stopped"):
            self.assertEqual((outcomes[name].status, outcomes[name].meta["reason"]), (AssistStatus.BUDGET_EXHAUSTED, name))
        self.assertEqual((sent_meanwhile, quota.reserves), ([VISION_PROBE_TASK_ID], 0))
        self.assertEqual(outcomes["first"].status, AssistStatus.COMPLETED)

    def test_a_waiting_run_probes_itself_when_the_probe_it_waited_for_left_no_result(self) -> None:
        provider, probing, release = self.held_probe(AssistProviderError("rate_limited", "429"), {"digits": "4821"})
        check = ClaimWatch(digits=lambda: "4821")
        runner = AssistRunner(provider, config=VISION_ON, vision_check=check)
        quota = CountingQuota(max_seconds=1000)
        outcomes: dict[str, Any] = {}
        threads = [self.start_run(runner, AssistBudget(timeout_s=30), outcomes, "first")]
        try:
            self.assertTrue(probing.wait(5))
            threads.append(self.start_run(runner, AssistBudget(timeout_s=30, session=quota), outcomes, "second"))
            self.assertTrue(check.waiting.wait(5))
        finally:
            release.set()
            for thread in threads:
                thread.join(5)
        self.assertEqual((outcomes["first"].status, outcomes["second"].status), (AssistStatus.UNAVAILABLE, AssistStatus.COMPLETED))
        self.assertEqual([request.task_id for request in provider.calls], [VISION_PROBE_TASK_ID] * 2 + ["plan.image_transcribe"])
        self.assertEqual(quota.reserves, 2)
        self.assertIs(check.state("deepseek", "deepseek-flash"), True)

    def test_render_digits_png(self) -> None:
        self.assertTrue(render_digits_png("4821").startswith(b"\x89PNG"))

    def test_unverified_transcriptions_must_cite_an_image_of_the_batch(self) -> None:
        class Citing(TranscribeTask):
            def verify(self, answer, candidates):
                rows = {"rows": answer["rows"]}
                return [
                    AssistItemResult.unverifiable("i1", rows, [candidates.refs["t1"]]),
                    AssistItemResult.unverifiable("i2", rows, [candidates.refs["i1"], candidates.refs["t1"]]),
                    AssistItemResult.unverifiable("i3", rows, [candidates.refs["i1"], "plan-image:" + "f" * 64]),
                ]

        candidates = AssistCandidates(
            {"images": [{"image_id": "i1"}], "texts": [{"id": "t1", "text": "混凝土"}]},
            {"i1": "plan-image:" + self.image.sha256, "t1": "cad:84194:7F7"},
        )
        provider = ScriptedProvider([TRANSCRIPT], model="deepseek-flash", backend="deepseek")
        outcome = AssistRunner(provider, config=VISION_ON).run(Citing(), candidates, images=[self.image])
        self.assertEqual(
            states(outcome),
            [
                ("i1", "dropped", "evidence_not_in_closed_set"),
                ("i2", "unverifiable_transcription", None),
                ("i3", "dropped", "evidence_not_in_closed_set"),
            ],
        )

    def test_vision_needs_the_project_switch_and_a_whitelisted_model(self) -> None:
        task = TranscribeTask()
        disabled = AssistRunner(self.vision_provider({"digits": "4821"}), config=ON).run(task, self.candidates, images=[self.image])
        self.assertEqual((disabled.status, disabled.meta["reason"]), (AssistStatus.DISABLED, "vision_disabled"))
        off_task = on(project=ProjectAssistSettings(enabled=True, tasks={task.task_id: False}))
        task_first = AssistRunner(self.vision_provider({"digits": "4821"}), config=off_task).run(task, self.candidates, images=[self.image])
        self.assertEqual(task_first.meta["reason"], "task_disabled")
        pro = self.vision_provider({"digits": "4821"}, model="deepseek-v4-pro")
        refused = AssistRunner(pro, config=VISION_ON).run(task, self.candidates, images=[self.image])
        self.assertEqual((refused.status, refused.meta["reason"]), (AssistStatus.UNAVAILABLE, "vision_model_not_allowed"))
        self.assertEqual(pro.calls, [])

    def test_self_check_runs_once_then_images_are_sent(self) -> None:
        check = VisionSelfCheck(digits=lambda: "4821")
        provider = self.vision_provider({"digits": "4821"})
        first, second = self.run_twice(provider, check)
        self.assertEqual((first.status, second.status), (AssistStatus.COMPLETED, AssistStatus.COMPLETED))
        self.assertEqual([request.task_id for request in provider.calls], [VISION_PROBE_TASK_ID, "plan.image_transcribe", "plan.image_transcribe"])
        self.assertEqual(len(provider.calls[0].images), 1)
        self.assertEqual(provider.calls[1].images, (self.image,))
        self.assertEqual(first.items[0].evidence_refs, ("plan-image:" + self.image.sha256,))

    def test_failed_self_check_marks_vision_unavailable_for_a_day(self) -> None:
        clock = FakeClock()
        check = VisionSelfCheck(digits=lambda: "4821", clock=clock)
        provider = self.vision_provider({"digits": ""})
        with tempfile.TemporaryDirectory() as tmp:
            audit = AssistAuditLog(Path(tmp) / "calls.jsonl")
            runner = AssistRunner(provider, config=VISION_ON, vision_check=check, audit=audit, clock=clock)
            first = runner.run(TranscribeTask(), self.candidates, images=[self.image])
            clock.advance(3600)
            second = runner.run(TranscribeTask(), self.candidates, images=[self.image])
            clock.advance(VISION_RETRY_AFTER_S)
            runner.run(TranscribeTask(), self.candidates, images=[self.image])
            records = audit.read()
        for outcome in (first, second):
            self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.UNAVAILABLE, "vision_self_check_failed"))
        self.assertEqual([request.task_id for request in provider.calls], [VISION_PROBE_TASK_ID, VISION_PROBE_TASK_ID])
        self.assertEqual([record["passed"] for record in records if record["record_type"] == "AssistVisionCheck"], [False, False])

    def test_wrong_digits_fail_the_self_check(self) -> None:
        for reading in ({"digits": "4827"}, {"digits": "1234"}, {"digits": 4821}, {"text": "4821"}):
            with self.subTest(reading=reading):
                check = VisionSelfCheck(digits=lambda: "4821")
                provider = self.vision_provider(reading)
                first, second = self.run_twice(provider, check)
                for outcome in (first, second):
                    self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.UNAVAILABLE, "vision_self_check_failed"))
                self.assertEqual([request.task_id for request in provider.calls], [VISION_PROBE_TASK_ID])
                self.assertIs(check.state("deepseek", "deepseek-flash"), False)

    def test_schema_invalid_or_truncated_probe_is_remembered(self) -> None:
        for failure in (
            AssistProviderError("invalid_output", "schema mismatch", reason=OutcomeReason.SCHEMA_MISMATCH),
            AssistProviderError("invalid_output", "not JSON", reason=OutcomeReason.INVALID_JSON),
            AssistProviderError("truncated", "finish_reason=length"),
            AssistProviderError("unsupported_image", "model takes no images", reason=OutcomeReason.UNSUPPORTED_IMAGE),
        ):
            with self.subTest(kind=str(failure.kind), reason=str(failure.reason)):
                check = VisionSelfCheck(digits=lambda: "4821")
                provider = self.vision_provider(failure)
                first, second = self.run_twice(provider, check)
                for outcome in (first, second):
                    self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.UNAVAILABLE, "vision_self_check_failed"))
                self.assertEqual(len(provider.calls), 1)

    def test_probe_transport_failure_is_not_remembered(self) -> None:
        for failure, status in (
            (AssistProviderError("timeout", "slow"), AssistStatus.TIMEOUT),
            (AssistProviderError("rate_limited", "429"), AssistStatus.UNAVAILABLE),
            (AssistProviderError("server_error", "502"), AssistStatus.UNAVAILABLE),
        ):
            with self.subTest(kind=str(failure.kind)):
                check = VisionSelfCheck(digits=lambda: "4821")
                provider = self.vision_provider(failure)
                outcome = AssistRunner(provider, config=VISION_ON, vision_check=check).run(TranscribeTask(), self.candidates, images=[self.image])
                self.assertEqual(outcome.status, status)
                self.assertIsNone(check.state("deepseek", "deepseek-flash"))

    def test_hung_probe_is_abandoned_at_the_deadline(self) -> None:
        release = threading.Event()

        def script(request: AssistRequest):
            if request.task_id == VISION_PROBE_TASK_ID:
                release.wait(5)
                return {"digits": "4821"}
            return TRANSCRIPT

        provider = LiveScriptedProvider(script, model="deepseek-flash", backend="deepseek")
        check = VisionSelfCheck(digits=lambda: "4821")
        budget = AssistBudget(timeout_s=0.3, min_call_s=0.05, abandon_grace_s=0.2)
        started = time.monotonic()
        try:
            outcome = AssistRunner(provider, config=VISION_ON, vision_check=check).run(TranscribeTask(), self.candidates, budget, images=[self.image])
            elapsed = time.monotonic() - started
            remembered = check.state("deepseek", "deepseek-flash")
        finally:
            release.set()
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.TIMEOUT, "call_timeout"))
        self.assertLess(elapsed, 0.9)
        self.assertIsNone(remembered)

    def test_harness_errors_in_the_probe_propagate(self) -> None:
        for error in (ScriptExhausted("script ran out"), ReplayMiss("no sample")):
            with self.subTest(error=type(error).__name__), self.assertRaises(type(error)):
                AssistRunner(
                    self.vision_provider(error), config=VISION_ON, vision_check=VisionSelfCheck(digits=lambda: "4821")
                ).run(TranscribeTask(), self.candidates, images=[self.image])

    def test_probe_waits_for_a_process_slot(self) -> None:
        entered, release = threading.Event(), threading.Event()

        def hold(request: AssistRequest) -> dict:
            entered.set()
            release.wait(5)
            return accept_all(request)

        task = resolve_task(max_cases_per_call=1)
        holder = threading.Thread(
            target=lambda: AssistRunner(ScriptedProvider(hold), config=on(max_concurrency=1)).run(
                task, make_cases(task, 1), AssistBudget(timeout_s=10)
            )
        )
        holder.start()
        try:
            self.assertTrue(entered.wait(5))
            check = VisionSelfCheck(digits=lambda: "4821")
            provider = self.vision_provider({"digits": "4821"})
            config = on(project=ProjectAssistSettings(enabled=True, vision=True), max_concurrency=1)
            outcome = AssistRunner(provider, config=config, vision_check=check).run(
                TranscribeTask(), self.candidates, AssistBudget(timeout_s=0.4, min_call_s=0.1), images=[self.image]
            )
        finally:
            release.set()
            holder.join(5)
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.BUDGET_EXHAUSTED, "concurrency_limit"))
        self.assertEqual(provider.calls, [])
        self.assertIsNone(check.state("deepseek", "deepseek-flash"))

    def test_probe_waits_for_a_slot_that_frees(self) -> None:
        entered, release = threading.Event(), threading.Event()

        def hold(request: AssistRequest) -> dict:
            entered.set()
            release.wait(5)
            return accept_all(request)

        task = resolve_task(max_cases_per_call=1)
        holder = threading.Thread(
            target=lambda: AssistRunner(ScriptedProvider(hold), config=on(max_concurrency=1)).run(
                task, make_cases(task, 1), AssistBudget(timeout_s=10)
            )
        )
        holder.start()
        timer = threading.Timer(0.2, release.set)
        try:
            self.assertTrue(entered.wait(5))
            timer.start()
            provider = self.vision_provider({"digits": "4821"})
            config = on(project=ProjectAssistSettings(enabled=True, vision=True), max_concurrency=1)
            outcome = AssistRunner(provider, config=config, vision_check=VisionSelfCheck(digits=lambda: "4821")).run(
                TranscribeTask(), self.candidates, AssistBudget(timeout_s=3.0, min_call_s=0.1), images=[self.image]
            )
        finally:
            release.set()
            timer.cancel()
            holder.join(5)
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertEqual([request.task_id for request in provider.calls], [VISION_PROBE_TASK_ID, "plan.image_transcribe"])

    def test_refused_probe_admission_returns_the_process_slot(self) -> None:
        provider = self.vision_provider({"digits": "4821"})
        outcome = AssistRunner(provider, config=VISION_ON, vision_check=VisionSelfCheck(digits=lambda: "4821")).run(
            TranscribeTask(), self.candidates, AssistBudget(session=StingyQuota()), images=[self.image]
        )
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.BUDGET_EXHAUSTED, "session_quota"))
        self.assertEqual((requests_in_flight(), provider.calls), (0, []))

    def test_probe_time_is_settled_with_the_session(self) -> None:
        quota = SessionQuota(max_seconds=100)
        provider = self.vision_provider({"digits": "4821"})
        outcome = AssistRunner(provider, config=VISION_ON, vision_check=VisionSelfCheck(digits=lambda: "4821")).run(
            TranscribeTask(), self.candidates, AssistBudget(call_timeout_s=30, session=quota), images=[self.image]
        )
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertEqual([request.task_id for request in provider.calls], [VISION_PROBE_TASK_ID, "plan.image_transcribe"])
        self.assertEqual(quota.snapshot()["seconds_reserved"], 0.0)

    def test_the_probe_is_an_off_request_at_every_level(self) -> None:
        for level in ("off", "high", "max"):
            with self.subTest(level=level):
                task = TranscribeTask()
                task.thinking = level
                quota = SessionQuota(max_seconds=2000)
                provider = self.vision_provider({"digits": "4821"})
                outcome = AssistRunner(provider, config=VISION_ON, vision_check=VisionSelfCheck(digits=lambda: "4821")).run(
                    task, self.candidates, AssistBudget(timeout_s=900, session=quota), images=[self.image]
                )
                self.assertEqual(outcome.status, AssistStatus.COMPLETED)
                probe, call = provider.calls
                self.assertEqual(probe.task_id, VISION_PROBE_TASK_ID)
                self.assertEqual((probe.timeout_s, probe.max_tokens), (VISION_PROBE_CALL_S, 4096))
                self.assertEqual(VISION_PROBE_CALL_S, 20.0)
                self.assertEqual((call.timeout_s, call.thinking), (level_budget(level).call_timeout_s, level))
        capped = self.vision_provider({"digits": "4821"})
        AssistRunner(capped, config=VISION_ON, vision_check=VisionSelfCheck(digits=lambda: "4821")).run(
            TranscribeTask(), self.candidates, AssistBudget(call_timeout_s=5), images=[self.image]
        )
        self.assertEqual(capped.calls[0].timeout_s, 5.0)

    def test_image_requests_carry_their_own_identity(self) -> None:
        seen: list[dict[str, Any]] = []

        def identity(**call: Any) -> dict[str, Any] | None:
            seen.append(call)
            return backend_request_identity(
                "deepseek", thinking=call["thinking"], max_tokens=call["max_tokens"], images=call["images"]
            )

        provider = ScriptedProvider([TRANSCRIPT], model="deepseek-flash", backend="deepseek", identity=identity)
        runner = AssistRunner(provider, config=VISION_ON)
        [with_image] = runner.preview(TranscribeTask(), self.candidates, images=[self.image])
        [without] = runner.preview(TranscribeTask(), self.candidates)
        self.assertEqual(
            seen,
            [
                {"task_id": "plan.image_transcribe", "prompt_version": "pit-test-1", "thinking": "off", "max_tokens": 4096, "images": True},
                {"task_id": "plan.image_transcribe", "prompt_version": "pit-test-1", "thinking": "off", "max_tokens": 4096, "images": False},
            ],
        )
        self.assertEqual(with_image.identity, backend_request_identity("deepseek", thinking="off", max_tokens=4096, images=True))
        self.assertNotEqual(with_image.identity, without.identity)
        self.assertNotEqual(with_image.request_hash, without.request_hash)
        outcome = runner.run(TranscribeTask(), self.candidates, images=[self.image])
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertEqual(provider.calls[0].identity, with_image.identity)
        self.assertEqual(provider.calls[0].request_hash, with_image.request_hash)

    def test_unexpected_failures_are_internal_error(self) -> None:
        class BrokenCheck(VisionSelfCheck):
            def state(self, backend: str, model: str) -> bool | None:
                raise RuntimeError("check store unreadable")

        provider = self.vision_provider({"digits": "4821"})
        outcome = AssistRunner(provider, config=VISION_ON, vision_check=BrokenCheck()).run(
            TranscribeTask(), self.candidates, images=[self.image]
        )
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.UNAVAILABLE, "internal_error"))
        self.assertIn("internal error: RuntimeError: check store unreadable", outcome.meta["errors"])
        self.assertEqual(provider.calls, [])
        self.assertFalse(any(str(item.state) == "accepted" for item in outcome.items))

    def test_offline_providers_are_not_probed(self) -> None:
        provider = ScriptedProvider([TRANSCRIPT], model="deepseek-flash")
        outcome = AssistRunner(provider, config=VISION_ON, vision_check=VisionSelfCheck()).run(
            TranscribeTask(), self.candidates, images=[self.image]
        )
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertEqual(len(provider.calls), 1)


class AdapterTests(AssistTestCase):
    """The thin adapter over cdm_ir.llm.provider.LLMProvider, exercised with a fake provider object."""

    def test_adapter_uses_the_wp01_call(self) -> None:
        fake = FakeLLMProvider([llm_response('{"digits": "4821"}', cache_hit=True, latency_ms=0, usage={})] * 3)
        adapter = LLMProviderAdapter(fake)
        image = AssistImage("i1", render_digits_png("4821"))
        request = AssistRequest(
            prompt="请返回 JSON",
            output_schema={"type": "object"},
            task_id="t.x",
            prompt_version="v1",
            request_hash="sha256:" + "0" * 64,
            timeout_s=7.5,
            images=(image,),
        )
        reply = adapter.complete(request)
        [call] = fake.calls
        self.assertEqual((call["sample_index"], call["timeout_s"], call["images"]), (0, 7.5, [image.data]))
        self.assertEqual((call["thinking"], call["max_tokens"]), ("off", 4096))
        adapter.complete(dataclasses.replace(request, images=(), max_tokens=1234))
        adapter.complete(dataclasses.replace(request, images=(), thinking="high"))
        self.assertEqual([(c["thinking"], c["max_tokens"]) for c in fake.calls[1:]], [("off", 1234), ("high", 65536)])
        self.assertEqual(call["output_schema"], {"type": "object"})
        self.assertEqual(
            (reply.text, reply.model, reply.finish_reason, reply.usage, reply.latency_ms, reply.cache_hit),
            ('{"digits": "4821"}', "deepseek-flash", "stop", {}, 0, True),
        )
        self.assertEqual((adapter.backend, adapter.model, adapter.reasoning_effort, is_offline_provider(adapter)), ("deepseek", "deepseek-flash", "none", False))
        self.assertEqual((adapter.base_url, adapter.image_preparation), (None, backend_image_preparation("deepseek")))

    def test_adapter_coerces_odd_responses(self) -> None:
        request = AssistRequest(
            prompt="x", output_schema={"type": "object"}, task_id="t.x", prompt_version="v1", request_hash="sha256:" + "0" * 64, timeout_s=5.0
        )
        odd = SimpleNamespace(text=None, model=None, finish_reason=None, usage=None, latency_ms=float("inf"), cache_hit=None)
        reply = LLMProviderAdapter(FakeLLMProvider([odd])).complete(request)
        self.assertEqual((reply.text, reply.model, reply.finish_reason, reply.usage, reply.latency_ms), ("", "deepseek-flash", "stop", {}, None))
        with self.assertRaises(AssistProviderError):
            LLMProviderAdapter(FakeLLMProvider([SimpleNamespace(text=123)])).complete(request)

    def test_backend_error_kinds_are_classified(self) -> None:
        expected = {
            "timeout": ProviderErrorKind.TIMEOUT,
            "rate_limited": ProviderErrorKind.RATE_LIMITED,
            "server_error": ProviderErrorKind.SERVER_ERROR,
            "truncated": ProviderErrorKind.TRUNCATED,
            "disabled": ProviderErrorKind.DISABLED,
            "invalid_json": ProviderErrorKind.INVALID_OUTPUT,
            "schema_mismatch": ProviderErrorKind.INVALID_OUTPUT,
            "empty": ProviderErrorKind.INVALID_OUTPUT,
            "incomplete": ProviderErrorKind.INVALID_OUTPUT,
            "malformed": ProviderErrorKind.INVALID_OUTPUT,
            "credentials": ProviderErrorKind.UNAVAILABLE,
            "bad_request": ProviderErrorKind.UNAVAILABLE,
            "auth": ProviderErrorKind.UNAVAILABLE,
            "payment": ProviderErrorKind.UNAVAILABLE,
            "http_error": ProviderErrorKind.UNAVAILABLE,
            "network": ProviderErrorKind.UNAVAILABLE,
            "unsupported_image": ProviderErrorKind.UNSUPPORTED_IMAGE,
        }
        for kind, mapped in expected.items():
            with self.subTest(kind=kind):
                self.assertEqual(classify_provider_error(HttpBackendError(kind, f"{kind} happened")).kind, mapped)
        self.assertEqual(classify_provider_error(LLMProviderError("model cannot read images")).kind, ProviderErrorKind.UNAVAILABLE)
        self.assertEqual(classify_provider_error(TimeoutError()).kind, ProviderErrorKind.TIMEOUT)
        self.assertEqual(classify_provider_error(ValueError("bad schema")).kind, ProviderErrorKind.UNAVAILABLE)
        self.assertEqual(classify_provider_error(RecursionError()).reason, OutcomeReason.MALFORMED_RESPONSE)
        self.assertEqual(len(str(classify_provider_error(RuntimeError("x" * 5000)))), len("RuntimeError: ") + 5000)

    def test_runner_maps_adapter_failures_without_retrying(self) -> None:
        task = resolve_task()
        rows = {
            "rate_limited": ("unavailable", "rate_limited"),
            "server_error": ("unavailable", "server_error"),
            "timeout": ("timeout", "call_timeout"),
            "schema_mismatch": ("invalid_output", "schema_mismatch"),
            "empty": ("invalid_output", "empty_response"),
            "incomplete": ("invalid_output", "incomplete_response"),
            "malformed": ("invalid_output", "malformed_response"),
            "auth": ("unavailable", "provider_error"),
        }
        for kind, (status, reason) in rows.items():
            with self.subTest(kind=kind):
                fake = FakeLLMProvider([HttpBackendError(kind, f"{kind}!"), answer_prompt])
                outcome = AssistRunner(LLMProviderAdapter(fake), config=ON).run(task, make_cases(task), AssistBudget(max_calls=4))
                self.assertEqual((str(outcome.status), outcome.meta["reason"]), (status, reason))
                self.assertEqual(len(fake.calls), 1)

    def test_backend_truncation_splits_the_batch(self) -> None:
        task = resolve_task()
        fake = FakeLLMProvider([HttpBackendError("truncated", "cut off at max_tokens"), answer_prompt, answer_prompt])
        outcome = AssistRunner(LLMProviderAdapter(fake), config=ON).run(task, make_cases(task, 4), AssistBudget(max_calls=1))
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        self.assertEqual(len(fake.calls), 3)
        self.assertEqual(outcome.meta["usage"], {"prompt_tokens": 1800, "completion_tokens": 240})

    def test_adapter_hashes_like_the_replay_provider(self) -> None:
        task = resolve_task()
        cases = make_cases(task)
        image = AssistImage("i1", render_digits_png("4821"))
        live = AssistRunner(LLMProviderAdapter(FakeLLMProvider([]))).preview(task, cases)[0]
        remote = FakeLLMProvider([])
        remote.base_url = "https://proxy.example.invalid/v1"
        adapter = LLMProviderAdapter(remote)
        with tempfile.TemporaryDirectory() as tmp:
            replayed = AssistRunner(ReplayProvider(tmp)).preview(task, cases)[0]
            like = ReplayProvider.like(adapter, tmp)
            moved = AssistRunner(adapter).preview(task, cases, [image])[0]
            moved_replay = AssistRunner(like).preview(task, cases, [image])[0]
            default_replay = AssistRunner(ReplayProvider(tmp)).preview(task, cases, [image])[0]
        self.assertEqual(live.request_hash, replayed.request_hash)
        self.assertEqual(moved.request_hash, moved_replay.request_hash)
        self.assertNotEqual(moved.request_hash, default_replay.request_hash)

    def test_deepseek_factory_pins_the_model(self) -> None:
        with mock.patch("cdm_ir.llm.provider.LLMProvider.deepseek", return_value=FakeLLMProvider([])) as factory:
            adapter = LLMProviderAdapter.deepseek()
        factory.assert_called_once_with(model="deepseek-flash", use_cache=False, cache_dir=None, base_url=None, key_resolver=None)
        self.assertEqual(adapter.model, "deepseek-flash")
        drifted = FakeLLMProvider([])
        drifted.model = "deepseek-v4-pro"
        with mock.patch("cdm_ir.llm.provider.LLMProvider.deepseek", return_value=drifted):
            with self.assertRaises(ValueError):
                LLMProviderAdapter.deepseek()

    def test_availability_hook(self) -> None:
        task = resolve_task()
        adapter = LLMProviderAdapter(FakeLLMProvider([]), available=lambda: False)
        outcome = AssistRunner(adapter, config=ON).run(task, make_cases(task))
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.UNAVAILABLE, "provider_not_ready"))


class AggregateTests(AssistTestCase):
    def test_an_attempted_failure_outranks_budget_exhaustion(self) -> None:
        task = resolve_task(max_cases_per_call=1)
        c1, c2 = make_cases(task, 2)
        with tempfile.TemporaryDirectory() as tmp:
            cache = LLMCache(Path(tmp) / "llm")
            AssistRunner(ScriptedProvider(["not json"]), config=ON, cache=cache).run(task, [c2])
            outcome = AssistRunner(ScriptedProvider([]), config=ON, cache=cache).run(task, [c1, c2], AssistBudget(max_calls=0))
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.INVALID_OUTPUT, "invalid_json"))
        self.assertEqual(outcome.meta["cache"], {"hits": 1, "misses": 0})

    def test_partial_reports_the_first_failure(self) -> None:
        task = resolve_task(max_cases_per_call=1)
        script = {"c1": accept_all, "c2": lambda request: "not json", "c3": lambda request: AssistProviderError("timeout", "slow")}
        provider = ScriptedProvider(lambda request: script[prompt_case_ids(request)[0]](request))
        outcome = AssistRunner(provider, config=ON).run(task, make_cases(task, 3), AssistBudget(max_calls=3, max_concurrency=1))
        self.assertEqual((outcome.status, outcome.meta["reason"]), (AssistStatus.PARTIAL, "invalid_json"))
        self.assertEqual(states(outcome), [("c1", "accepted", None), ("c2", "dropped", "invalid_output"), ("c3", "not_attempted", "timeout")])


if __name__ == "__main__":
    unittest.main()
