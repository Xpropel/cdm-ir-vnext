"""INT-0 (b): a result that asks for the same call again (``data.assist.poll_after_s``)
makes that call a poll, not a repeat: in the bridge's repeat guard (the real one, through
``invoke_capability``) and in the harness agent. Providers are scripted and held, so no
test touches the network."""

from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from cdm_ir.capabilities.assist_support import AssistServices
from cdm_ir.capabilities.assist_tools import ASSIST_RESOLVE_ID, assist_resolve_spec, executors
from cdm_ir.capabilities.envelope import wrap_ok
from cdm_ir.capabilities.registry import CapabilityRegistry
from cdm_ir.harness import (
    AgentLimits,
    ContextCompiler,
    ModelConfig,
    ModelGateway,
    ModelResponse,
    RequestHeader,
    SessionEventStore,
    SkillRegistry,
    SupervisorAgent,
    ToolCall,
    ToolSchema,
)
from cdm_ir.harness.admission import (
    REPEATED_IDENTICAL_CALL_CODE,
    asks_same_call_again,
    tool_call_signature,
    tool_result_cite_ref,
)
from cdm_ir.harness.context import FakeFactQueryProvider
from cdm_ir.harness.model_gateway import FakeProviderAdapter
from cdm_ir.harness.runtime import FakeToolRuntime
from cdm_ir.kernel import RecordScope
from cdm_ir.llm.assist import AssistEvidence, AssistOption, AssistRegistry, AssistRequest, ClosedChoiceTask, ScriptedProvider
from cdm_ir.vnext.desktop_bridge.tool_invoke import InvokeRepeatGuard, invoke_capability, signature


PROJECT = "project:int0-guard"
DRAWING = "84201"
OTHER = "84202"
TASK = "drawing.note_value"
ARGS = {"task": TASK, "drawing_ids": [DRAWING]}
CANDIDATE = f"ground.drawing-candidate:{1:032x}@1"


def running(poll: Any = ..., *, wrap: bool = False) -> dict:
    """An ``assist.resolve`` result whose job still runs; ``poll`` left out when ``...``."""

    block: dict[str, Any] = {"status": "running", "task": TASK, "model_calls": 0}
    if poll is not ...:
        block["poll_after_s"] = poll
    envelope = {"capability_id": ASSIST_RESOLVE_ID, "status": "empty", "data": {"assist": block}}
    return {"result": envelope} if wrap else envelope


class AsksSameCallAgainTests(unittest.TestCase):
    def test_only_a_non_negative_whole_number_of_seconds_asks(self) -> None:
        for poll, expected in ((0, True), (15, True), (300, True), (-1, False), (True, False), (False, False),
                               ("60", False), (60.0, False), (None, False)):
            with self.subTest(poll=poll):
                self.assertIs(asks_same_call_again(running(poll)), expected)
        self.assertFalse(asks_same_call_again(running()))

    def test_anything_but_an_assist_block_does_not_ask(self) -> None:
        for result in (None, [], "poll_after_s", {}, {"data": None}, {"data": {"assist": None}},
                       {"data": {"poll_after_s": 30}}, {"poll_after_s": 30}, running(30, wrap=True)):
            with self.subTest(result=result):
                self.assertFalse(asks_same_call_again(result))


class SignatureTests(unittest.TestCase):
    def test_the_drawing_read_is_part_of_the_key(self) -> None:
        self.assertEqual(signature(ASSIST_RESOLVE_ID, ARGS), tool_call_signature(ASSIST_RESOLVE_ID, ARGS))
        self.assertEqual(
            signature(ASSIST_RESOLVE_ID, ARGS, drawing=DRAWING),
            f"{tool_call_signature(ASSIST_RESOLVE_ID, ARGS)}@{DRAWING}",
        )
        self.assertNotEqual(
            signature(ASSIST_RESOLVE_ID, ARGS, drawing=DRAWING), signature(ASSIST_RESOLVE_ID, ARGS, drawing=OTHER),
        )

    def test_is_repeated_takes_the_key_or_the_call(self) -> None:
        guard = InvokeRepeatGuard()
        key = signature(ASSIST_RESOLVE_ID, ARGS, drawing=DRAWING)
        self.assertEqual(
            [guard.is_repeated("s1", key), guard.is_repeated("s1", ASSIST_RESOLVE_ID, ARGS, drawing=DRAWING),
             guard.is_repeated("s1", key)],
            [False, False, True],
        )

    def test_a_result_resets_only_the_call_it_answers(self) -> None:
        guard = InvokeRepeatGuard()
        key = signature(ASSIST_RESOLVE_ID, ARGS, drawing=DRAWING)
        for _ in range(2):
            guard.is_repeated("s1", key)
        guard.note_result("s1", signature(ASSIST_RESOLVE_ID, ARGS), running(30))  # without the drawing: not this call
        guard.note_result("s2", key, running(30))  # another session's
        guard.note_result("s1", key, running())  # asks for nothing
        self.assertTrue(guard.is_repeated("s1", key))
        guard.note_result("s1", key, running(30))
        self.assertEqual([guard.is_repeated("s1", key) for _ in range(3)], [False, False, True])


# --------------------------------------------------------------------------- the bridge


class Sheets:
    """The part of the sheet entity port the task's builder and ``assist.resolve`` read."""

    def __init__(self, sheets: dict[str, list[tuple[str, str]]]) -> None:
        self.sheets = sheets

    def drawing_ids(self):
        return tuple(self.sheets)

    def resolve_drawing_id(self, token: str):
        return token if token in self.sheets else None

    def cache_token(self, drawing_id: str):
        return hashlib.sha256(json.dumps(self.sheets.get(drawing_id)).encode()).hexdigest()


def note_registry() -> AssistRegistry:
    task = ClosedChoiceTask(
        TASK, "nv-int0-1", "判断说明里抗渗等级的取值；只能引用给出的证据。",
        task_label="说明取值", enabled_by_default=True,
    )
    options = [AssistOption("o1", "取值在同一行", "verbatim"), AssistOption("o2", "与本构件无关")]

    def build(build):
        return [
            task.make_case(
                f"c{index}", f"cad:{build.drawing_id}:{handle}", "抗渗等级的取值在哪里？", options,
                [AssistEvidence("e1", f"cad:{build.drawing_id}:{handle}", text, "same_line")],
                value_pattern=r"P(6|8|10|12)",
            )
            for index, (handle, text) in enumerate(build.entities.sheets.get(build.drawing_id) or (), start=1)
        ] or None

    registry = AssistRegistry()
    registry.register(task, scope="drawing", builder=build)
    return registry


class Held:
    """Abstains once released: until then the job stays running."""

    def __init__(self) -> None:
        self.release = threading.Event()

    def __call__(self, request: AssistRequest) -> dict:
        self.release.wait(10.0)
        return {"task": request.task_id, "decisions": []}


class Canvas:
    def __init__(self, drawing: str | None) -> None:
        self.drawing = drawing

    def get_state(self, project_id: str):
        return {"project_id": project_id, "drawing_id": self.drawing} if self.drawing else None


class BridgeGuardTests(unittest.TestCase):
    """``invoke_capability`` with the real ``InvokeRepeatGuard`` and the real ``assist.resolve``."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="int0-guard-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        settings = root / "settings" / "project.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"assist": {"enabled": True}}), encoding="utf-8")
        held = Held()
        self.provider = ScriptedProvider(held)
        self.services = AssistServices(
            project_ref=PROJECT,
            proposals_path=root / "workspace" / "assist.jsonl",
            audit_path=root / "assist" / "calls.jsonl",
            jobs_path=root / "assist" / "jobs.jsonl",
            project_settings_path=settings,
            entities=Sheets({DRAWING: [("1B1", "说明1：抗渗等级P8")], OTHER: [("2B1", "说明1：抗渗等级P6")]}),
            environ={"CDM_IR_ASSIST": "1"},
            provider=self.provider,
            registry=note_registry(),
            wait_cap_s=0.02,
        )
        self.addCleanup(self.services.close)
        self.addCleanup(held.release.set)  # runs before the services close
        catalog = CapabilityRegistry()
        spec = assist_resolve_spec()
        catalog.register(spec, executors(self.services)[spec.capability_id])
        self.canvas = Canvas(DRAWING)
        self.hub = hub_for(catalog, self.canvas)
        self.guard = InvokeRepeatGuard()

    def call(self, arguments: dict | None = None) -> dict:
        body = {"capability_id": ASSIST_RESOLVE_ID, "session_id": "s1", "arguments": dict(arguments or ARGS)}
        return invoke_capability(self.hub, body, repeat_guard=self.guard)["value"]

    def spend_the_wait(self) -> None:
        waits = self.services.session_waits("s1")
        waits.charge(waits.max_seconds)

    def test_polls_on_an_open_drawing_are_not_repeats(self) -> None:
        outputs = [self.call() for _ in range(5)]
        for output in outputs:
            self.assertEqual(output["data"]["assist"]["status"], "running", output)
            self.assertGreaterEqual(output["data"]["assist"]["poll_after_s"], 15)
        self.assertEqual(len(self.provider.calls), 1)

    def test_once_the_session_cannot_wait_the_third_identical_call_is_refused(self) -> None:
        outputs = [self.call() for _ in range(2)]
        self.spend_the_wait()
        outputs += [self.call() for _ in range(3)]
        self.assertEqual(
            [output["data"]["assist"].get("poll_after_s") is not None for output in outputs[:4]],
            [True, True, False, False],
        )
        for output in outputs[2:4]:
            self.assertEqual(output["data"]["assist"]["status"], "running")
            self.assertIn("等待额度已用完", output["data"]["recovery_hint"])
        self.assertEqual(outputs[4]["error"]["code"], REPEATED_IDENTICAL_CALL_CODE)

    def test_the_same_call_on_another_drawing_is_another_call(self) -> None:
        self.spend_the_wait()
        codes = []
        for drawing in (DRAWING, DRAWING, OTHER, OTHER, OTHER):
            self.canvas.drawing = drawing
            codes.append((self.call({**ARGS, "drawing_ids": [drawing]}).get("error") or {}).get("code"))
        self.assertEqual(codes, [None, None, None, None, REPEATED_IDENTICAL_CALL_CODE])


def hub_for(catalog: CapabilityRegistry, canvas: Canvas) -> SimpleNamespace:
    session = SimpleNamespace(
        session_id="s1", project_id="p1", turns=[], skill_ids=[], project_ref=PROJECT,
        drawing_id=DRAWING, sheet_ref=None, disciplines=(), allowed_object_types=(),
    )
    runtime = SimpleNamespace(
        layout=SimpleNamespace(ground_index=Path("/nonexistent/int0-guard/ground.sqlite")),
        ground=None, workspace=None, capability_registry=lambda: catalog,
    )
    return SimpleNamespace(
        get=lambda _session_id: session,
        runtime=lambda _project_id: runtime,
        display=SimpleNamespace(port=lambda: canvas),
    )


class TrimmedArgumentsTests(unittest.TestCase):
    """The key is made from the arguments as sent: trimming a padded fact ref later does not
    keep a poll from resetting its count."""

    def test_polls_with_a_padded_fact_ref_are_not_repeats(self) -> None:
        seen: list[dict] = []

        def probe(parameters, _context):
            seen.append(dict(parameters))
            return {**wrap_ok(ASSIST_RESOLVE_ID, "probe", {}), "data": running(30)["data"]}

        probe.capability_id = ASSIST_RESOLVE_ID
        catalog = CapabilityRegistry()
        catalog.register(assist_resolve_spec(), probe)
        hub, guard = hub_for(catalog, Canvas(DRAWING)), InvokeRepeatGuard()
        body = {"capability_id": ASSIST_RESOLVE_ID, "session_id": "s1", "arguments": {"fact_refs": [f" {CANDIDATE} "]}}
        outputs = [invoke_capability(hub, body, repeat_guard=guard)["value"] for _ in range(4)]
        self.assertEqual([output.get("error") for output in outputs], [None] * 4)
        self.assertEqual(seen, [{"fact_refs": [CANDIDATE]}] * 4)


# --------------------------------------------------------------------------- the harness agent


class HarnessAgentTests(unittest.TestCase):
    """``SupervisorAgent`` counts identical calls itself; a result asking for the same call
    again resets that count, and a refusal cites the last real answer, not a poll."""

    def run_agent(self, results: list[dict]) -> tuple[int, list[dict]]:
        """The model makes ``len(results) + extra`` identical calls; returns how many reached the
        tool and the refusals' logged results."""

        tmp = tempfile.TemporaryDirectory(prefix="int0-agent-")
        self.addCleanup(tmp.cleanup)
        queue = list(results)
        reached: list[int] = []

        def handler(_arguments):
            reached.append(1)
            return queue.pop(0) if queue else {"status": "ok", "data": {"assist": {"status": "completed"}}}

        calls = len(results) + 2
        responses = [
            ModelResponse("AUTO", {}, tool_calls=(ToolCall(f"call-{index}", ASSIST_RESOLVE_ID, dict(ARGS)),))
            for index in range(1, calls + 1)
        ]
        responses.append(ModelResponse("AUTO", {"status": "completed", "answer": "好的。", "citations": [], "answer_kind": "chat"}))
        schema = ToolSchema(ASSIST_RESOLVE_ID, "模型辅助判读", {"type": "object"}, {"type": "object"})
        events = Path(tmp.name) / "events.jsonl"
        agent = SupervisorAgent(
            event_store=SessionEventStore(events),
            skill_registry=SkillRegistry.builtin(),
            context_compiler=ContextCompiler(FakeFactQueryProvider(())),
            model_gateway=ModelGateway(FakeProviderAdapter(responses)),
            tool_runtime=FakeToolRuntime((schema,), {ASSIST_RESOLVE_ID: handler}),
            model_config=ModelConfig(provider="fake", model="fake-model"),
            limits=AgentLimits(max_steps=calls + 2, max_tool_calls=calls + 2),
        )
        header = RequestHeader(
            request_id="r1", session_id="agent-s1", goal="hello",
            scope=RecordScope(project_ref=PROJECT), skill_ids=("constitution.grounded",),
        )
        agent.run(header)
        rows = [json.loads(line) for line in events.read_text(encoding="utf-8").splitlines() if line]
        refused = [
            row["payload"]["tool_result"] for row in rows
            if row["event_type"] == "tool_result" and row["payload"]["tool_result"].get("error_code") == REPEATED_IDENTICAL_CALL_CODE
        ]
        return len(reached), refused

    def test_polls_are_not_counted_and_a_refusal_cites_the_final_result(self) -> None:
        reached, refused = self.run_agent([running(30), running(0, wrap=True), running()])
        # Three polls-or-results reach the tool, then the first extra identical call; the second extra is refused.
        self.assertEqual(reached, 4)
        self.assertEqual([row["cite_ref"] for row in refused], [tool_result_cite_ref("call-3")])

    def test_without_a_poll_the_third_identical_call_is_refused(self) -> None:
        reached, refused = self.run_agent([running()])
        self.assertEqual(reached, 2)
        self.assertEqual([row["cite_ref"] for row in refused], [tool_result_cite_ref("call-1")])


if __name__ == "__main__":
    unittest.main()
