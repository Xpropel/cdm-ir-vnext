"""WP0-3: ``assist.resolve`` through the ToolRuntime, the proposal stream and the
read-only overlay. Each test builds a catalog holding only ``assist.resolve``; the
provider is scripted, so no test touches the network."""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from cdm_ir.capabilities.assist_support import (
    AssistServices,
    ProposalBook,
    discover_task_modules,
    expected_fingerprints,
    load_task_registry,
    stored_proposal,
)
from cdm_ir.capabilities.assist_background import (
    DRAWINGS_CHANGED,
    FAILURE_COOLDOWN_S,
    ORIGIN_PREWARM,
    PROJECT_BUDGET,
    SWITCH_CHECK_S,
    TYPICAL_CALL_S,
    AssistBackground,
    UnitRun,
    _JobStop,
    _ProjectCharges,
)
from cdm_ir.capabilities import assist_tools
from cdm_ir.capabilities.assist_tools import (
    ASSIST_RESOLVE_ID,
    ASSIST_RESOLVE_TIMEOUT_S,
    MAX_FACT_REFS,
    POLL_MAX_S,
    POLL_MIN_S,
    RESPONSE_BUDGET,
    STOP,
    assist_resolve_spec,
    executors,
)
from cdm_ir.capabilities.envelope import host_rendered_bytes
from cdm_ir.capabilities.models import GroundedAction
from cdm_ir.capabilities.paging import INLINE_BUDGET
from cdm_ir.capabilities.registry import CapabilityRegistry
from cdm_ir.capabilities.runtime import FORBIDDEN_PARAMETER_KEYS, ToolRuntime, ToolRuntimeDenied
from cdm_ir.kernel import RecordScope
from cdm_ir.kernel.contracts import RecordOrigin
from cdm_ir.llm.assist import (
    JOB_MAX_CALLS,
    AssistBudget,
    AssistCallContext,
    AssistCandidates,
    AssistEvidence,
    AssistOption,
    AssistRegistry,
    AssistRequest,
    CheckName,
    Checks,
    ClosedChoiceTask,
    ExpectedItem,
    SchemaTask,
    ScriptedProvider,
    check_closed_ids,
    check_number_verbatim,
    resolve_refs,
)
from cdm_ir.llm.assist import jobs as jobs_module
from cdm_ir.llm.assist.budget import INTERNAL_DEADLINE_FRACTION
from cdm_ir.llm.assist.jobs import COMPLETED, LOCKS_DIR, RUNNING_ELSEWHERE, AssistJobs, JobControl, JobResult
from cdm_ir.workspace import Claim, PropertyHypothesis, RelationDraft, WorkspaceStore


PROJECT = "project:assist-test"
ON = {"assist": {"enabled": True}}
OPTIONS = (AssistOption("o1", "取值在同一行", "verbatim"), AssistOption("o2", "与本构件无关"))
P_GRADE = r"P(6|8|10|12)"


# --------------------------------------------------------------------------- tasks


def fact_task(**overrides: Any) -> ClosedChoiceTask:
    params: dict[str, Any] = {"task_label": "候选消歧", "enabled_by_default": True, **overrides}
    return ClosedChoiceTask(
        params.pop("task_id", "drawing.candidate_resolve"),
        params.pop("prompt_version", "dcr-test-1"),
        "判断抗渗等级的取值位置；只能引用给出的证据。",
        **params,
    )


def sheet_task(**overrides: Any) -> ClosedChoiceTask:
    params: dict[str, Any] = {"task_label": "说明取值", "enabled_by_default": True, **overrides}
    return ClosedChoiceTask(
        params.pop("task_id", "drawing.note_value"),
        params.pop("prompt_version", "nv-test-1"),
        "判断说明里抗渗等级的取值；只能引用给出的证据。",
        **params,
    )


CLAUSE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["items"],
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "value_text"],
                "properties": {"id": {"type": "string"}, "value_text": {"type": "string"}},
            },
        }
    },
}


class ClauseTask(SchemaTask):
    """A project-scope schema task: the numbers of the notes, verbatim."""

    task_id = "structure.test_clause"
    prompt_version = "tc-test-1"
    task_label = "说明数值"
    instructions = "列出每条说明里的数值；只引用给出的 id。"
    answer_schema = CLAUSE_SCHEMA
    answer_example = {"items": [{"id": "q1", "value_text": "120"}]}
    enabled_by_default = True

    def verify(self, answer, candidates):
        rows = {row["id"]: row for row in candidates.view["clauses"]}
        results = []
        for index, item in enumerate(answer["items"], start=1):
            checks = Checks(f"i{index}")
            row = rows.get(item["id"])
            if checks.run(CheckName.CLOSED_IDS, check_closed_ids([item["id"]], rows)):
                checks.run(CheckName.VERBATIM, check_number_verbatim(item["value_text"], [row["text"]]))
            results.append(checks.result(
                payload={"value_text": item["value_text"]},
                evidence_refs=resolve_refs([item["id"]], candidates.refs) if row else (),
                subject_ref=candidates.refs.get(item["id"]),
            ))
        return results


def clause_fingerprint(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


class KeyedClauseTask(ClauseTask):
    """ClauseTask with fingerprints of the clause text alone (no prompt version in them)."""

    task_id = "structure.test_keyed"
    prompt_version = "tk-test-1"

    def fingerprint_of(self, text: str) -> str:
        return clause_fingerprint(text)

    def expected_items(self, candidates):
        return [
            ExpectedItem(f"i{index}", candidates.refs[row["id"]], self.fingerprint_of(row["text"]))
            for index, row in enumerate(candidates.view["clauses"], start=1)
        ]

    def verify(self, answer, candidates):
        rows = {row["id"]: row for row in candidates.view["clauses"]}
        results = []
        for index, item in enumerate(answer["items"], start=1):
            checks = Checks(f"i{index}")
            row = rows.get(item["id"])
            if checks.run(CheckName.CLOSED_IDS, check_closed_ids([item["id"]], rows)):
                checks.run(CheckName.VERBATIM, check_number_verbatim(item["value_text"], [row["text"]]))
            results.append(checks.result(
                payload={"value_text": item["value_text"]},
                evidence_refs=resolve_refs([item["id"]], candidates.refs) if row else (),
                subject_ref=candidates.refs.get(item["id"]),
                fingerprint=self.fingerprint_of(row["text"]) if row else None,
            ))
        return results


class KeyedClauseTaskV2(KeyedClauseTask):
    prompt_version = "tk-test-2"


class HiddenInputClauseTask(KeyedClauseTask):
    """Items also checked against an input the model is not shown (A1 checks its bindings
    against the level table): ``inputs["checked_against"]`` enters the fingerprints, the
    other inputs (a reader version, another frame's levels) enter nothing."""

    task_id = "structure.test_hidden_input"

    def __init__(self) -> None:
        self.inputs = {"checked_against": "a", "reader_version": "readers/1", "elsewhere": "x"}

    def fingerprint_of(self, text: str) -> str:
        return clause_fingerprint(f"{text}|{self.inputs['checked_against']}")


def evidence_ref(record: dict) -> str:
    candidate = record["value"]["candidate"]
    return f"cad:{candidate['drawing_id']}:{candidate['handle']}"


def fact_builder(task: ClosedChoiceTask):
    def build(build):
        return [
            task.make_case(
                f"c{index}", record["record_id"], "抗渗等级的取值在哪里？", list(OPTIONS),
                [AssistEvidence("e1", evidence_ref(record), record["value"]["candidate"]["raw_text"], "same_line")],
                value_pattern=P_GRADE,
            )
            for index, record in enumerate(build.records, start=1)
        ]

    return build


def sheet_builder(task: ClosedChoiceTask):
    def build(build):
        lines = build.entities.sheets.get(build.drawing_id) or ()
        return [
            task.make_case(
                f"c{index}", f"cad:{build.drawing_id}:{handle}", "抗渗等级的取值在哪里？", list(OPTIONS),
                [AssistEvidence("e1", f"cad:{build.drawing_id}:{handle}", text, "same_line")],
                value_pattern=P_GRADE,
            )
            for index, (handle, text) in enumerate(lines, start=1)
        ] or None

    return build


def clause_builder(build):
    lines = [
        (drawing, handle, text)
        for drawing, rows in build.entities.sheets.items()
        for handle, text in rows
    ]
    if not lines:
        return None
    return AssistCandidates(
        view={"clauses": [{"id": f"q{index}", "text": text} for index, (_d, _h, text) in enumerate(lines, 1)]},
        refs={f"q{index}": f"cad:{drawing}:{handle}" for index, (drawing, handle, _t) in enumerate(lines, 1)},
    )


def task_registry(*, fact=None, sheet=None, clause=True) -> AssistRegistry:
    registry = AssistRegistry()
    fact = fact or fact_task()
    sheet = sheet or sheet_task()
    registry.register(fact, scope="facts", routes=("test_extractor",), builder=fact_builder(fact))
    registry.register(sheet, scope="drawing", builder=sheet_builder(sheet))
    if clause:
        registry.register(ClauseTask(), scope="project", builder=clause_builder)
    return registry


# --------------------------------------------------------------------------- inputs


def candidate(
    number: int, text: str | None = None, *, extractor: str = "test_extractor", drawing: str = "84194",
    revision: int = 1,
) -> dict:
    key = f"ground.drawing-candidate:{number:032x}"
    return {
        "record_id": f"{key}@{revision}",
        "stable_key": key,
        "fact_kind": "drawing_candidate",
        "scope": {"project_ref": PROJECT},
        "value": {"candidate": {
            "extractor_id": extractor, "drawing_id": drawing, "handle": f"{number:X}A1",
            "raw_text": text if text is not None else f"KZ{number} 抗渗等级P8",
        }},
    }


class FakeIndex:
    def __init__(self, records=()) -> None:
        self.records = {record["record_id"]: record for record in records}

    def add(self, record: dict) -> None:
        self.records[record["record_id"]] = record

    def get(self, ref: str):
        return self.records.get(ref)

    def latest_record_ids(self, stable_keys):
        latest: dict[str, str] = {}
        for ref, record in self.records.items():
            key = record.get("stable_key")
            if key in stable_keys and (key not in latest or int(ref.rsplit("@", 1)[1]) > int(latest[key].rsplit("@", 1)[1])):
                latest[key] = ref
        return latest


class FakeSheets:
    """The part of ``SheetEntityPort`` builders and ``assist.resolve`` use."""

    def __init__(self, sheets: dict[str, list[tuple[str, str]]], numbers: dict[str, str] | None = None) -> None:
        self.sheets = sheets
        self.numbers = numbers or {}

    def drawing_ids(self):
        return tuple(self.sheets)

    def resolve_drawing_id(self, token: str):
        if token in self.sheets:
            return token
        return next((drawing for drawing, number in self.numbers.items() if number == token), None)

    def cache_token(self, drawing_id: str):
        return hashlib.sha256(json.dumps(self.sheets.get(drawing_id)).encode()).hexdigest()


def sheets_of(count: int, *, lines: int = 1, text: str = "抗渗等级P8") -> FakeSheets:
    return FakeSheets({
        f"{84200 + number}": [(f"{line + 1:X}B{number}", f"说明{line + 1}：{text}") for line in range(lines)]
        for number in range(count)
    })


# --------------------------------------------------------------------------- answers


def prompt_input(request: AssistRequest) -> dict:
    return json.loads(request.prompt.split("\n", 1)[1])


def answer_with(value: str = "P8", option: str = "o1"):
    def answer(request: AssistRequest) -> dict:
        view = prompt_input(request)["candidates"]
        if "clauses" in view:
            return {"items": [{"id": row["id"], "value_text": re.findall(r"\d+", row["text"])[-1]} for row in view["clauses"]]}
        decision = {"option_id": option, "evidence_ids": ["e1"]}
        if option == "o1":
            decision.update(value_text=value, value_from="e1")
        return {"task": request.task_id, "decisions": [{"case_id": case["case_id"], **decision} for case in view["cases"]]}

    return answer


def abstain(request: AssistRequest) -> dict:
    return {"task": request.task_id, "decisions": []}


class Answers:
    """The scripted provider's answer, swappable between calls."""

    def __init__(self, answer) -> None:
        self.answer = answer

    def __call__(self, request: AssistRequest):
        return self.answer(request)


# --------------------------------------------------------------------------- harness


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


class Harness:
    """A temp project with ``assist.resolve`` alone in a catalog, called through ``ToolRuntime``.
    Model work runs in background jobs unless ``background=False``."""

    def __init__(
        self,
        case: unittest.TestCase,
        *,
        records=(),
        sheets: Any = ...,
        settings: dict | None = ON,
        environ: dict | None = None,
        provider: Any = None,
        registry: AssistRegistry | None = None,
        clock: Any = None,
        wall_clock: Any = None,
        background: bool = True,
        wait_cap_s: float | None = None,
        cache: bool = False,
        job_workers: int = jobs_module.DEFAULT_JOB_WORKERS,
    ) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="assist-capability-")
        case.addCleanup(tmp.cleanup)
        self.case = case
        self.root = Path(tmp.name)
        self.settings_path = self.root / "settings" / "project.json"
        self.proposals_path = self.root / "workspace" / "assist.jsonl"
        self.jobs_path = self.root / "assist" / "jobs.jsonl"
        self.set_settings(settings)
        self.index = FakeIndex(records)
        self.sheets = FakeSheets({}) if sheets is ... else sheets
        self.registry = registry if registry is not None else task_registry()
        self.answers = Answers(answer_with())
        self.provider = provider if provider is not None else ScriptedProvider(self.answers)
        self.environ = {"CDM_IR_ASSIST": "1"} if environ is None else environ
        self.clock = clock or time.monotonic
        self.wall_clock = wall_clock or time.time
        self.background = background
        self.wait_cap_s = wait_cap_s
        self.cache = cache
        self.job_workers = job_workers
        self.restart()

    def restart(self, **overrides: Any) -> AssistServices:
        """New services on the same files, as a restarted process has them (the old ones closed)."""

        old = getattr(self, "services", None)
        if old is not None:
            old.close()
        for name, value in overrides.items():
            setattr(self, name, value)
        self.services = AssistServices(
            project_ref=PROJECT,
            proposals_path=self.proposals_path,
            audit_path=self.root / "assist" / "calls.jsonl",
            cache_dir=self.root / "cache" / "llm" if self.cache else None,
            jobs_path=self.jobs_path,
            project_settings_path=self.settings_path,
            entities=self.sheets,
            index=self.index,
            environ=self.environ,
            provider=self.provider,
            registry=self.registry,
            clock=self.clock,
            wall_clock=self.wall_clock,
            background=self.background,
            wait_cap_s=self.wait_cap_s,
            job_workers=self.job_workers,
        )
        self.case.addCleanup(self.services.close)
        self.catalog = CapabilityRegistry()
        spec = assist_resolve_spec()
        self.catalog.register(spec, executors(self.services)[spec.capability_id])
        return self.services

    def journal(self) -> list[dict]:
        if not self.jobs_path.is_file():
            return []
        return [json.loads(line) for line in self.jobs_path.read_text(encoding="utf-8").splitlines() if line]

    def set_settings(self, settings: dict | None) -> None:
        if settings is None:
            self.settings_path.unlink(missing_ok=True)
            return
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings_path.write_text(json.dumps(settings), encoding="utf-8")

    def call(self, parameters: dict, *, session: str = "desktop:s1") -> dict:
        """``parameters`` through the runtime; a drawing task naming no drawings names every
        sheet (what such a call ran on before ``drawing_ids`` was required)."""

        refs = parameters.get("fact_refs")
        return call_through_runtime(
            self.catalog, self.scoped(parameters), allowed=tuple(refs) if isinstance(refs, list) else (), session=session,
        )

    def scoped(self, parameters: dict) -> dict:
        entry = self.registry.find(str(parameters.get("task") or ""))
        if entry is None or entry.scope != "drawing" or {"drawing_ids", "fact_refs"} & set(parameters) or not self.sheets:
            return parameters
        return {**parameters, "drawing_ids": list(self.sheets.drawing_ids())}

    def stream(self) -> list[dict]:
        if not self.proposals_path.is_file():
            return []
        return [json.loads(line) for line in self.proposals_path.read_text(encoding="utf-8").splitlines() if line]


def call_through_runtime(
    catalog: CapabilityRegistry, parameters: dict, *, allowed=(), session: str = "desktop:s1",
) -> dict:
    spec, _executor = catalog.resolve(ASSIST_RESOLVE_ID, assist_resolve_spec().version)
    digest = hashlib.sha256(ASSIST_RESOLVE_ID.encode("utf-8")).hexdigest()
    action = GroundedAction(
        action_id=f"test:{ASSIST_RESOLVE_ID}",
        goal="assist test",
        capability_id=ASSIST_RESOLVE_ID,
        capability_version=spec.version,
        parameters=parameters,
        scope=RecordScope(project_ref=PROJECT),
        allowed_fact_refs=("desktop:empty-context", *allowed),
        allowed_object_types=(),
        allowed_properties=(),
        required_validators=spec.validators,
        skill_ref="constitution.grounded",
        skill_content_hash=digest,
        context_snapshot_hash=digest,
        schema_content_hashes=(digest,),
        model_version_hash=digest,
        session_ref=session,
    )
    return ToolRuntime(catalog).execute(action).output


def subjects(output: dict) -> dict[str, dict]:
    return {row["fact_ref"]: row for row in output["data"]["subjects"]}


# --------------------------------------------------------------------------- tests


class WorkspaceStreamTests(unittest.TestCase):
    """§3.8 assumes the Workspace stream takes the assist records as they are; checked first."""

    def test_store_accepts_the_assist_record_kinds_and_subject_forms(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = WorkspaceStore(Path(tmp) / "workspace" / "assist.jsonl")
            scope = RecordScope(project_ref=PROJECT)
            subjects_ = (
                "ground:fact-1@1",
                f"ground.drawing-candidate:{'a' * 32}@1",
                "cad:84194:5E7B3",
                "plan:doc-1#p3",
                "plan-image:sha256:" + "b" * 64,
            )
            common = {"scope": scope, "evidence_refs": ("cad:84194:5E7B3",), "origin": RecordOrigin.LLM}
            for number, subject in enumerate(subjects_):
                value = PropertyHypothesis(
                    stable_key=f"assist:t.a:fp{number}:value", subject_ref=subject, property_name="impermeability",
                    value={"text": "P8"}, value_state="proposed", derivation_ref="assist-call:x",
                    validator_refs=("assist:t.a@v1",), **common,
                )
                choice = Claim(
                    stable_key=f"assist:t.a:fp{number}", subject_ref=subject, predicate="assist.t.a",
                    value={"items": [], "assist": {"task_id": "t.a"}}, basis="closed_option", **common,
                )
                content = Claim(
                    stable_key=f"assist:t.b:fp{number}", subject_ref=subject, predicate="assist.t.b",
                    value={"groups": [["一层", "首层"]]}, basis="verified_content", **common,
                )
                relation = RelationDraft(
                    stable_key=f"assist:t.c:fp{number}", relation_type="applies_to", source_ref=subject,
                    target_ref="cad:84194:1", rationale="范围为模型辅助判定", **common,
                )
                for record in (value, choice, content, relation):
                    written = store.append(record)
                    self.assertEqual(written["status"], "proposed")
                    self.assertEqual(written["origin"], "llm")
            revised = store.append(Claim(
                stable_key="assist:t.a:fp0", subject_ref=subjects_[0], predicate="assist.t.a",
                value={"items": [1]}, basis="closed_option", revision=2,
                supersedes_refs=("assist:t.a:fp0@1",), **common,
            ))
            self.assertEqual(revised["record_id"], "assist:t.a:fp0@2")
            with self.assertRaises(ValueError):  # one record type per stable key
                store.append(PropertyHypothesis(
                    stable_key="assist:t.a:fp0", subject_ref=subjects_[0], property_name="p", value={"text": "P8"},
                    value_state="proposed", revision=3, supersedes_refs=("assist:t.a:fp0@2",), **common,
                ))
            records = list(store.iter_records())
            self.assertEqual(len(records), 4 * len(subjects_) + 1)
            self.assertEqual({type(record).__name__ for record in records}, {"PropertyHypothesis", "Claim", "RelationDraft"})


class ResolveFactsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.records = [candidate(number) for number in (1, 2, 3)]
        self.refs = [record["record_id"] for record in self.records]

    def test_verified_proposals_come_back_with_their_evidence(self) -> None:
        harness = Harness(self, records=self.records)
        output = harness.call({"fact_refs": self.refs})
        self.assertEqual(output["status"], "ok")
        self.assertEqual(output["data"]["assist"]["status"], "completed")
        self.assertEqual(output["data"]["assist"]["model_calls"], 1)
        self.assertEqual(len(harness.provider.calls), 1)
        proposals = output["data"]["proposals"]
        self.assertEqual([row["subject_ref"] for row in proposals], self.refs)
        first = proposals[0]
        self.assertEqual(first["provenance"], "llm_assisted")
        self.assertEqual(first["answer"]["value_text"], "P8")
        self.assertEqual(first["answer"]["option_id"], "o1")
        self.assertEqual(first["evidence"], [{"ref": "cad:84194:1A1", "text": "KZ1 抗渗等级P8"}])
        self.assertNotIn("value_span", first["answer"])
        self.assertTrue(first["proposal_ref"].startswith("assist:drawing.candidate_resolve:sha256:"))
        self.assertTrue(first["proposal_ref"].endswith(":value@1"))
        self.assertEqual(output["refs"]["drafts"], [row["proposal_ref"] for row in proposals])
        self.assertEqual(output["refs"]["facts"], [])
        self.assertEqual({row["state"] for row in subjects(output).values()}, {"proposed"})
        stream = harness.stream()
        self.assertEqual(len(stream), 3)
        self.assertEqual({record["record_type"] for record in stream}, {"PropertyHypothesis"})
        self.assertTrue(all(record["origin"] == "llm" and record["status"] == "proposed" for record in stream))
        self.assertEqual(stream[0]["value"]["text"], "P8")
        self.assertEqual(stream[0]["value"]["assist"]["task_id"], "drawing.candidate_resolve")
        audit = [json.loads(line) for line in (harness.root / "assist" / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertTrue(audit)
        self.assertEqual({line["capability_id"] for line in audit}, {ASSIST_RESOLVE_ID})
        self.assertEqual({line["session_ref"] for line in audit}, {"desktop:s1"})
        self.assertLessEqual(host_rendered_bytes(output), INLINE_BUDGET)

    def test_an_answered_candidate_is_read_back_and_a_changed_answer_is_a_revision(self) -> None:
        record = candidate(1, "KZ1 抗渗等级P8，局部P10")
        harness = Harness(self, records=[record])
        ref = record["record_id"]
        first = harness.call({"fact_refs": [ref]})
        again = harness.call({"fact_refs": [ref]})
        self.assertEqual(len(harness.provider.calls), 1)
        self.assertEqual(len(harness.stream()), 1)
        self.assertTrue(again["data"]["proposals"][0]["unchanged"])
        self.assertEqual(again["data"]["proposals"][0]["proposal_ref"], first["data"]["proposals"][0]["proposal_ref"])
        self.assertEqual(subjects(again)[ref]["state"], "proposed")
        self.assertTrue(subjects(again)[ref]["answered_before"])
        self.assertEqual(again["data"]["assist"]["reason"], "answered_before")
        self.assertEqual(again["data"]["assist"]["model_calls"], 0)
        self.assertNotIn("poll_after_s", again["data"]["assist"])

        background = harness.services.background
        unit = background.unit(harness.registry.find("drawing.candidate_resolve"), "facts", records=[record])

        def rerun() -> None:
            background.run_unit(unit, AssistBudget.for_job("max", planned=1), context=AssistCallContext(PROJECT))

        harness.answers.answer = answer_with("P10")
        rerun()
        stream = harness.stream()
        self.assertEqual(len(stream), 2)
        self.assertEqual(stream[1]["revision"], 2)
        self.assertEqual(stream[1]["supersedes_refs"], [stream[0]["record_id"]])
        changed = harness.call({"fact_refs": [ref]})
        self.assertEqual(changed["data"]["proposals"][0]["answer"]["value_text"], "P10")

        harness.answers.answer = answer_with(option="o2")
        rerun()
        stream = harness.stream()
        self.assertEqual(stream[-1]["record_type"], "Claim")
        self.assertEqual(stream[-1]["basis"], "closed_option")
        self.assertFalse(stream[-1]["stable_key"].endswith(":value"))
        unvalued = harness.call({"fact_refs": [ref]})
        self.assertEqual([row["answer"]["option_id"] for row in unvalued["data"]["proposals"]], ["o2"])
        live = harness.services.overlay().read("drawing.candidate_resolve", {"project_ref": PROJECT})
        self.assertEqual([row["option_id"] for row in live], ["o2"])
        self.assertEqual(len(harness.provider.calls), 3)

    def test_refs_without_a_record_or_a_task_are_reported_not_guessed(self) -> None:
        stray = candidate(4, extractor="other_extractor")
        harness = Harness(self, records=[*self.records, stray])
        missing = f"ground.drawing-candidate:{'f' * 32}@1"
        output = harness.call({"fact_refs": [missing, stray["record_id"]]})
        self.assertEqual(output["status"], "empty")
        self.assertEqual(subjects(output)[missing]["state"], "not_found")
        self.assertEqual(subjects(output)[stray["record_id"]]["state"], "no_assist_task")
        self.assertEqual(harness.provider.calls, [])
        self.assertIn("不在图纸事实里，或没有对应的辅助任务", output["data"]["recovery_hint"])
        self.assertEqual(output["data"]["assist"]["reason"], "nothing_to_ask")

    def test_abstentions_and_drops_store_nothing_and_are_not_asked_again(self) -> None:
        harness = Harness(self, records=self.records)
        harness.answers.answer = abstain
        output = harness.call({"fact_refs": self.refs})
        self.assertEqual(output["status"], "empty")
        self.assertEqual({row["state"] for row in subjects(output).values()}, {"abstained"})
        self.assertEqual(harness.stream(), [])
        again = harness.call({"fact_refs": self.refs})
        self.assertEqual(len(harness.provider.calls), 1)
        self.assertEqual({row["state"] for row in subjects(again).values()}, {"abstained"})
        self.assertTrue(all(row["answered_before"] for row in subjects(again).values()))
        self.assertIn("之前已判读过", again["data"]["recovery_hint"])
        harness.restart()
        self.assertEqual(len(harness.provider.calls), 1)
        self.assertEqual({row["state"] for row in subjects(harness.call({"fact_refs": self.refs})).values()}, {"abstained"})
        self.assertEqual(len(harness.provider.calls), 1)

        harness = Harness(self, records=self.records)
        harness.answers.answer = answer_with("P6")  # not in the evidence: dropped by the verbatim check
        output = harness.call({"fact_refs": self.refs})
        self.assertEqual(output["status"], "empty")
        self.assertEqual({row["state"] for row in subjects(output).values()}, {"dropped"})
        self.assertEqual(harness.stream(), [])
        self.assertIn("通过核对", output["data"]["recovery_hint"])

    def test_failed_runs_count_as_no_assist(self) -> None:
        for answer, status in ((RuntimeError("boom"), "unavailable"), ("not json", "invalid_output")):
            with self.subTest(status=status):
                harness = Harness(self, records=self.records, provider=ScriptedProvider(lambda _r, a=answer: a))
                output = harness.call({"fact_refs": self.refs})
                self.assertEqual(output["status"], "empty")
                self.assertEqual(output["data"]["assist"]["status"], status)
                self.assertEqual(harness.stream(), [])
                self.assertIn("继续使用确定性结果", output["data"]["recovery_hint"])
                self.assertEqual(harness.services.overlay().read("drawing.candidate_resolve", {}), ())

    def test_a_task_module_without_a_builder_fails_its_run_only(self) -> None:
        registry = AssistRegistry()
        registry.register(fact_task(), scope="facts", routes=("test_extractor",), builder=None)
        harness = Harness(self, records=self.records, registry=registry)
        output = harness.call({"fact_refs": self.refs})
        self.assertEqual(output["status"], "empty")
        self.assertEqual(output["data"]["runs"][0]["reason"], "builder_failed")
        self.assertEqual({row["reason"] for row in subjects(output).values()}, {"builder_failed"})
        self.assertEqual(harness.provider.calls, [])

    def test_subjects_of_a_batch_left_unsent_are_offered_again(self) -> None:
        records = [candidate(number) for number in range(1, 25)]
        refs = [record["record_id"] for record in records]
        task = fact_task(max_cases_per_call=1)
        registry = AssistRegistry()
        registry.register(task, scope="facts", routes=("test_extractor",), builder=fact_builder(task))
        harness = Harness(self, records=records, registry=registry)
        output = harness.call({"fact_refs": refs})
        self.assertEqual(len(harness.provider.calls), JOB_MAX_CALLS)  # a job's own request cap
        waiting = [ref for ref, row in subjects(output).items() if row["state"] == "not_attempted"]
        self.assertEqual(len(waiting), len(refs) - JOB_MAX_CALLS)
        self.assertEqual({subjects(output)[ref]["reason"] for ref in waiting}, {"max_calls"})
        self.assertEqual(output["next_hints"][0]["args"], {"fact_refs": waiting})
        again = harness.call({"fact_refs": refs})
        self.assertEqual(len(harness.provider.calls), len(refs))
        self.assertEqual({row["state"] for row in subjects(again).values()}, {"proposed"})
        self.assertEqual(sum(1 for row in subjects(again).values() if row.get("answered_before")), JOB_MAX_CALLS)


class ScopedRunTests(unittest.TestCase):
    def test_at_most_max_model_calls_requests_of_new_jobs_then_the_rest_is_named(self) -> None:
        harness = Harness(self, sheets=sheets_of(10))
        named = [f"{84200 + n}" for n in range(5)]
        with mock.patch.object(assist_tools, "MAX_MODEL_CALLS", 3):
            first = harness.call({"task": "drawing.note_value", "drawing_ids": named})
            self.assertEqual(len(harness.provider.calls), 3)
            self.assertEqual(first["data"]["assist"]["model_calls"], 3)
            self.assertEqual(first["data"]["assist"]["poll_after_s"], 0)
            pending = first["data"]["pending"]
            self.assertEqual(pending["count"], 2)
            self.assertEqual(pending["reason"], "max_calls")
            self.assertEqual(pending["drawing_ids"], ["84203", "84204"])
            self.assertEqual(first["next_hints"], [{
                "tool": ASSIST_RESOLVE_ID,
                "why": "还有 2 张图待处理，再调一次继续（已答过的直接读取，不再请求模型）",
                "args": {"task": "drawing.note_value", "drawing_ids": named},
            }])
            self.assertIn("还有 2 张图待处理", first["summary"])
            self.assertEqual({row["drawing_id"] for row in first["data"]["proposals"]}, set(named[:3]))

            second = harness.call({"task": "drawing.note_value", "drawing_ids": named})
        self.assertEqual(len(harness.provider.calls), 5)
        self.assertNotIn("pending", second["data"])
        self.assertNotIn("poll_after_s", second["data"]["assist"])
        self.assertEqual(second["next_hints"], [])
        rows = second["data"]["proposals"]
        self.assertEqual(len(rows), 5)
        self.assertEqual({row["drawing_id"] for row in rows if not row.get("unchanged")}, {"84203", "84204"})
        # the drawings not named are not asked
        self.assertEqual({row["drawing_id"] for row in rows}, set(named))

        third = harness.call({"task": "drawing.note_value", "drawing_ids": named})
        self.assertEqual(len(harness.provider.calls), 5)
        self.assertEqual(third["status"], "ok")
        self.assertTrue(all(row["unchanged"] for row in third["data"]["proposals"]))
        self.assertEqual(third["data"]["assist"]["model_calls"], 0)
        self.assertEqual(len(harness.stream()), 5)
        others = [f"{84200 + n}" for n in range(5, 10)]
        rest = harness.call({"task": "drawing.note_value", "drawing_ids": others})
        self.assertEqual(len(harness.provider.calls), 10)
        self.assertEqual({row["drawing_id"] for row in rest["data"]["proposals"]}, set(others))

    def test_a_drawing_that_needs_more_requests_than_are_left_waits(self) -> None:
        task = sheet_task(max_cases_per_call=1)
        registry = AssistRegistry()
        registry.register(task, scope="drawing", builder=sheet_builder(task))
        harness = Harness(self, sheets=sheets_of(3, lines=3), registry=registry)
        output = harness.call({"task": "drawing.note_value"})
        self.assertEqual(len(harness.provider.calls), 6)
        self.assertEqual(output["data"]["pending"]["drawing_ids"], ["84202"])
        self.assertEqual(output["data"]["pending"]["reason"], "max_calls")
        self.assertEqual({row["drawing_id"] for row in output["data"]["proposals"]}, {"84200", "84201"})
        again = harness.call({"task": "drawing.note_value"})
        self.assertEqual(len(harness.provider.calls), 9)
        self.assertEqual({row["drawing_id"] for row in again["data"]["proposals"] if not row.get("unchanged")}, {"84202"})

    def test_drawing_id_reads_an_answered_drawing_from_the_store(self) -> None:
        sheets = sheets_of(3)
        sheets.numbers = {"84201": "06/33"}
        harness = Harness(self, sheets=sheets)
        harness.call({"task": "drawing.note_value"})
        output = harness.call({"task": "drawing.note_value", "drawing_ids": ["06/33"]})
        self.assertEqual(len(harness.provider.calls), 3)
        self.assertEqual([row["drawing_id"] for row in output["data"]["proposals"]], ["84201"])
        self.assertTrue(output["data"]["proposals"][0]["unchanged"])
        self.assertEqual(output["data"]["assist"]["reason"], "answered_before")
        self.assertEqual(len(harness.stream()), 3)
        sheets.sheets["84201"] = [("1B1", "说明1：抗渗等级P8（修订）")]
        changed = harness.call({"task": "drawing.note_value", "drawing_ids": ["06/33"]})
        self.assertEqual(len(harness.provider.calls), 4)
        self.assertNotIn("unchanged", changed["data"]["proposals"][0])

        missing = harness.call({"task": "drawing.note_value", "drawing_ids": ["99/99"]})
        self.assertEqual(missing["status"], "error")
        self.assertEqual(missing["error"]["code"], "not_found")

    def test_task_names_come_from_the_registry(self) -> None:
        harness = Harness(self)
        for task in ("drawing.no_such_task", "drawing.candidate_resolve"):
            with self.subTest(task=task):
                output = harness.call({"task": task})
                self.assertEqual(output["status"], "error")
                self.assertEqual(output["error"]["code"], "invalid_args")
                self.assertIn("drawing.note_value", output["error"]["recovery_hint"])
                self.assertIn("structure.test_clause", output["error"]["recovery_hint"])
        project = harness.call({"task": "structure.test_clause", "drawing_ids": ["84200"]})
        self.assertEqual(project["error"]["code"], "invalid_args")
        self.assertEqual(harness.provider.calls, [])

    def test_project_task_stores_verified_content_keyed_on_its_candidates(self) -> None:
        sheets = FakeSheets({"84194": [("5A1", "板厚120"), ("5A2", "板厚150")]})
        harness = Harness(self, sheets=sheets)
        output = harness.call({"task": "structure.test_clause"})
        self.assertEqual(output["status"], "ok")
        self.assertEqual([row["answer"]["value_text"] for row in output["data"]["proposals"]], ["120", "150"])
        self.assertEqual([row["evidence"][0]["ref"] for row in output["data"]["proposals"]], ["cad:84194:5A1", "cad:84194:5A2"])
        stream = harness.stream()
        self.assertEqual(len(stream), 1)
        record = stream[0]
        self.assertEqual(record["record_type"], "Claim")
        self.assertEqual(record["basis"], "verified_content")
        self.assertEqual(record["predicate"], "assist.structure.test_clause")
        self.assertEqual(record["value"]["assist"]["keyed_on"], "candidates")
        self.assertEqual(len(record["value"]["items"]), 2)
        overlay = harness.services.overlay()
        self.assertEqual(len(overlay.read("structure.test_clause", {"project_ref": PROJECT})), 2)
        sheets.sheets["84194"][0] = ("5A1", "板厚130")
        self.assertEqual(overlay.read("structure.test_clause", {"project_ref": PROJECT}), ())

    def test_no_sheets_means_no_drawing_run(self) -> None:
        harness = Harness(self, sheets=None)
        output = harness.call({"task": "drawing.note_value", "drawing_ids": ["84200"]})
        self.assertEqual(output["status"], "empty")
        self.assertEqual(output["data"]["runs"][0]["reason"], "no_drawings")
        self.assertIn("没有可读的图纸数据", output["data"]["recovery_hint"])


class AgentTextTests(unittest.TestCase):
    """What the agent reads and may repeat (summary, warnings, hints) is Chinese: tasks by
    their ``task_label``, reasons in words; the codes stay in ``data``."""

    def assert_in_words(self, output: dict) -> None:
        texts = [output["summary"], *(output.get("warnings") or [])]
        texts += [hint["why"] for hint in output.get("next_hints") or []]
        texts += [output["data"]["recovery_hint"]] if output["data"].get("recovery_hint") else []
        for text in texts:
            self.assertNotRegex(text, r"[A-Za-z]")

    def test_results_name_tasks_and_reasons_in_words(self) -> None:
        records = [candidate(1)]
        quota = {"assist": {"enabled": True, "max_calls_per_session": 0}}
        outputs = {
            "sheets": Harness(self, sheets=sheets_of(2)).call({"task": "drawing.note_value"}),
            "facts": Harness(self, records=records).call({"fact_refs": [records[0]["record_id"]]}),
            "off": Harness(self, sheets=sheets_of(1), settings={"assist": {"enabled": False}}).call(
                {"task": "drawing.note_value"}
            ),
            "quota": Harness(self, sheets=sheets_of(3), settings=quota).call({"task": "drawing.note_value"}),
            "running": held(self, sheets=sheets_of(1))[0].call({"task": "drawing.note_value"}),
            "missing": Harness(self).call({"fact_refs": [f"ground.drawing-candidate:{'f' * 32}@1"]}),
        }
        for name, output in outputs.items():
            with self.subTest(name):
                self.assertNotEqual(output["status"], "error", output)
                self.assert_in_words(output)
        self.assertEqual(outputs["sheets"]["summary"], "说明取值：2 条模型提案已逐字核对并存入工作区（不是图纸事实）。")
        self.assertTrue(outputs["facts"]["summary"].startswith("候选消歧："))
        self.assertEqual(outputs["off"]["summary"], "说明取值：没有新的已核对提案（本项目未开启模型辅助）。")
        self.assertEqual(outputs["off"]["data"]["assist"]["reason"], "project_disabled")
        self.assertEqual(outputs["running"]["summary"], "说明取值：模型判读正在后台进行。")
        self.assertEqual(outputs["missing"]["summary"], "模型辅助判读：没有新的已核对提案。")

    def test_a_refused_call_names_the_task_in_words(self) -> None:
        harness = Harness(self, registry=task_registry())
        output = harness.call({"task": "structure.test_clause", "drawing_ids": ["84200"]})
        self.assertEqual(output["error"]["code"], "invalid_args")
        self.assertEqual(output["summary"], "模型辅助判读失败：说明数值按项目运行，不接受 drawing_ids")
        self.assertEqual(output["error"]["recovery_hint"], "去掉 drawing_ids，task 不变。")


class SwitchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.records = [candidate(1)]
        self.refs = [self.records[0]["record_id"]]

    def assert_switched_off(self, harness: Harness, reason: str) -> None:
        for parameters in ({"fact_refs": self.refs}, {"task": "drawing.note_value"}):
            output = harness.call(parameters)
            self.assertEqual(output["status"], "empty", parameters)
            self.assertEqual(output["data"]["assist"]["status"], "disabled")
            self.assertEqual(output["data"]["assist"]["reason"], reason)
            self.assertIn("未开启", output["data"]["recovery_hint"])
            self.assertIn("继续使用确定性结果", output["data"]["recovery_hint"])
            for text in (output["summary"], output["data"]["recovery_hint"]):
                self.assertNotIn(reason, text)
        self.assertEqual(harness.provider.calls, [])
        self.assertEqual(harness.stream(), [])

    def test_each_switch_turns_the_tool_into_empty_with_a_recovery_hint(self) -> None:
        cases = (
            ("assist_off", {}, ON),
            ("project_disabled", None, None),
            ("project_disabled", None, {"assist": {"enabled": False}}),
            ("project_settings_invalid", None, {"assist": {"enabled": "yes"}}),
            ("task_disabled", None, {"assist": {"enabled": True, "tasks": {
                "drawing.candidate_resolve": False, "drawing.note_value": False,
            }}}),
        )
        for reason, environ, settings in cases:
            with self.subTest(reason=reason, settings=settings):
                harness = Harness(
                    self, records=self.records, sheets=sheets_of(1), settings=settings,
                    environ={"CDM_IR_ASSIST": "1"} if environ is None else environ,
                )
                self.assert_switched_off(harness, reason)
                self.assertEqual(harness.services.overlay().enabled, reason == "task_disabled")

    def test_disabled_tasks_are_never_built(self) -> None:
        built = []
        registry = AssistRegistry()
        task = fact_task(enabled_by_default=False)
        registry.register(task, scope="facts", routes=("test_extractor",), builder=lambda build: built.append(build))
        harness = Harness(self, records=self.records, registry=registry)
        output = harness.call({"fact_refs": self.refs})
        self.assertEqual(output["data"]["assist"]["reason"], "task_disabled")
        self.assertEqual(built, [])

    def test_unwired_executor_answers_empty(self) -> None:
        output = executors(None)[ASSIST_RESOLVE_ID]({"task": "drawing.note_value"})
        self.assertEqual(output["status"], "empty")
        self.assertEqual(output["data"]["assist"]["reason"], "assist_not_wired")
        self.assertIn("继续使用确定性结果", output["data"]["recovery_hint"])


class BudgetTests(unittest.TestCase):
    def test_session_quota_counts_the_calls_that_start_model_work(self) -> None:
        settings = {"assist": {"enabled": True, "max_calls_per_session": 2}}
        records = [candidate(number) for number in (1, 2, 3)]
        harness = Harness(self, records=records, settings=settings)
        refs = [record["record_id"] for record in records]
        for ref in refs[:2]:
            self.assertEqual(harness.call({"fact_refs": [ref]})["status"], "ok")
        over = harness.call({"fact_refs": [refs[2]]})
        self.assertEqual(over["status"], "empty")
        self.assertEqual(over["data"]["assist"]["reason"], "session_quota")
        self.assertEqual(subjects(over)[refs[2]]["state"], "not_run")
        self.assertIn("额度已用完", over["data"]["recovery_hint"])
        self.assertEqual(len(harness.provider.calls), 2)
        for _ in range(3):  # reading what is answered is not counted
            self.assertEqual(harness.call({"fact_refs": refs[:2]})["status"], "ok")
        other = harness.call({"fact_refs": [refs[2]]}, session="desktop:s2")
        self.assertEqual(other["status"], "ok")
        self.assertEqual(len(harness.provider.calls), 3)
        self.assertEqual(harness.services.session_waits("desktop:s1").snapshot()["tool_calls"], 3)

    def test_session_quota_stops_a_drawing_run(self) -> None:
        settings = {"assist": {"enabled": True, "max_calls_per_session": 0}}
        harness = Harness(self, sheets=sheets_of(3), settings=settings)
        output = harness.call({"task": "drawing.note_value"})
        self.assertEqual(output["status"], "empty")
        self.assertEqual(output["data"]["pending"]["reason"], "session_quota")
        self.assertEqual(output["next_hints"], [])
        self.assertIn(f"还有 2 张图本次未处理：本会话的模型辅助额度已用完；{STOP}", output["warnings"])
        self.assertEqual(harness.provider.calls, [])

    def test_without_a_background_levels_above_off_are_refused_before_anything_is_built(self) -> None:
        built = []
        registry = AssistRegistry()
        task = sheet_task(thinking="high")
        registry.register(task, scope="drawing", builder=lambda build: built.append(build))
        harness = Harness(self, sheets=sheets_of(2), registry=registry, background=False)
        output = harness.call({"task": "drawing.note_value"})
        self.assertEqual(output["status"], "empty")
        self.assertEqual(output["data"]["assist"]["status"], "unavailable")
        self.assertEqual(output["data"]["assist"]["reason"], "budget_too_small_for_level")
        self.assertIn("放不进一次同步工具调用", output["data"]["recovery_hint"])
        self.assertEqual(built, [])
        self.assertEqual(harness.provider.calls, [])
        quota = harness.services.session_quota("desktop:s1", "high")
        self.assertEqual(quota.snapshot()["tool_calls"], 0)
        self.assertFalse(harness.jobs_path.exists())

        harness = Harness(self, sheets=sheets_of(2), registry=task_registry(sheet=sheet_task(thinking="max")))
        output = harness.call({"task": "drawing.note_value"})
        self.assertEqual(output["status"], "ok")
        self.assertEqual({request.thinking for request in harness.provider.calls}, {"max"})
        self.assertEqual({request.timeout_s for request in harness.provider.calls}, {600.0})

    def test_without_a_background_the_run_window_is_three_quarters_of_the_tool_timeout(self) -> None:
        clock = FakeClock()
        sent_at = []

        def slow(request: AssistRequest) -> None:
            sent_at.append(clock.now - start)
            clock.now += 15.0

        provider = ScriptedProvider(answer_with(), on_call=slow)
        registry = task_registry(sheet=sheet_task(thinking="off"))
        harness = Harness(self, sheets=sheets_of(5), provider=provider, clock=clock, registry=registry, background=False)
        start = clock.now
        output = harness.call({"task": "drawing.note_value"})
        # A 45 s window: requests at +0, +15 and +30 s, none at +45 s (a 60 s window would
        # send a fourth, a 30 s one only two); each is capped at the time left.
        self.assertEqual(sent_at, [0.0, 15.0, 30.0])
        for elapsed, request in zip(sent_at, provider.calls):
            self.assertLessEqual(request.timeout_s, 45.0 - elapsed)
        self.assertEqual([run["drawing_id"] for run in output["data"]["runs"]], ["84200", "84201", "84202"])
        self.assertEqual(output["data"]["pending"]["reason"], "deadline")
        self.assertEqual(output["data"]["pending"]["count"], 2)
        # left at the deadline is continued like max_calls: the hint and poll_after_s agree
        self.assertEqual(output["data"]["assist"]["poll_after_s"], 0)
        [hint] = output["next_hints"]
        self.assertEqual(hint["args"], {"task": "drawing.note_value", "drawing_ids": [f"{84200 + n}" for n in range(5)]})
        self.assertIn("再调一次继续", hint["why"])


class SizeTests(unittest.TestCase):
    def test_answer_stays_inside_the_inline_budget_and_says_what_was_cut(self) -> None:
        text = "抗渗等级P8；" + "说明" * 150
        harness = Harness(self, sheets=sheets_of(5, lines=16, text=text))
        output = harness.call({"task": "drawing.note_value"})
        self.assertEqual(output["status"], "truncated")
        self.assertLessEqual(host_rendered_bytes(output), RESPONSE_BUDGET)
        self.assertLess(RESPONSE_BUDGET, INLINE_BUDGET)
        self.assertEqual(output["counts"]["total"], 80)
        self.assertEqual(output["counts"]["returned"], len(output["data"]["proposals"]))
        self.assertTrue(output["counts"]["truncated"])
        cut = next(warning for warning in output["warnings"] if warning.startswith("本次 80 条提案只返回前"))
        self.assertIn("按单张图调用", cut)
        self.assertEqual(len(harness.stream()), 80)
        evidence_text = output["data"]["proposals"][0]["evidence"][0]["text"]
        self.assertLessEqual(len(evidence_text), 160)
        self.assertTrue(evidence_text.endswith("…"))

    def test_twenty_four_refs_fit(self) -> None:
        records = [candidate(number, f"KZ{number} 抗渗等级P8；" + "说明" * 70) for number in range(1, MAX_FACT_REFS + 1)]
        harness = Harness(self, records=records)
        output = harness.call({"fact_refs": [record["record_id"] for record in records]})
        self.assertEqual(output["status"], "ok")
        self.assertEqual(len(output["data"]["proposals"]), MAX_FACT_REFS)
        self.assertLessEqual(host_rendered_bytes(output), RESPONSE_BUDGET)


class ArgumentTests(unittest.TestCase):
    def test_exactly_one_form(self) -> None:
        harness = Harness(self, records=[candidate(1)])
        ref = candidate(1)["record_id"]
        for parameters in (
            {"fact_refs": [ref], "task": "drawing.note_value"},
            {"fact_refs": [ref], "drawing_ids": ["84194"]},
            {"drawing_ids": ["84194"]},
        ):
            with self.subTest(parameters=parameters):
                output = harness.call(parameters)
                self.assertEqual(output["status"], "error")
                self.assertEqual(output["error"]["code"], "invalid_args")
        self.assertEqual(harness.provider.calls, [])

    def test_the_executor_enforces_the_cap_without_the_schema(self) -> None:
        harness = Harness(self)
        executor = executors(harness.services)[ASSIST_RESOLVE_ID]
        refs = [candidate(number)["record_id"] for number in range(1, MAX_FACT_REFS + 2)]
        output = executor({"fact_refs": refs})
        self.assertEqual(output["error"]["code"], "invalid_args")
        self.assertIn("分批", output["error"]["recovery_hint"])
        self.assertEqual(executor({"fact_refs": refs[:MAX_FACT_REFS] + refs[:1]})["status"], "empty")

    def test_schema_rejects_more_than_the_cap_and_unknown_names(self) -> None:
        harness = Harness(self)
        refs = [candidate(number)["record_id"] for number in range(1, MAX_FACT_REFS + 2)]
        for parameters in ({"fact_refs": refs}, {"task": "drawing.note_value", "enabled": True}, {"task": "Bad Name"}):
            with self.subTest(parameters=list(parameters)):
                with self.assertRaises(ToolRuntimeDenied) as denied:
                    harness.call(parameters)
                self.assertEqual(denied.exception.code, "schema_validation_failed")

    def test_forbidden_argument_names_are_denied_before_the_executor(self) -> None:
        harness = Harness(self)
        for key in sorted(FORBIDDEN_PARAMETER_KEYS | {"settings_path"}):
            with self.subTest(key=key):
                with self.assertRaises(ToolRuntimeDenied) as denied:
                    harness.call({"task": "drawing.note_value", key: "x"})
                self.assertEqual(denied.exception.code, "denied_policy")
        names = set(assist_resolve_spec().input_schema["properties"])
        self.assertFalse(names & FORBIDDEN_PARAMETER_KEYS)
        self.assertFalse([name for name in names if name.endswith("_path")])
        self.assertEqual(harness.provider.calls, [])

    def test_refs_outside_the_allowed_closure_are_denied(self) -> None:
        harness = Harness(self, records=[candidate(1)])
        with self.assertRaises(ToolRuntimeDenied) as denied:
            call_through_runtime(harness.catalog, {"fact_refs": [candidate(1)["record_id"]]}, allowed=())
        self.assertEqual(denied.exception.code, "denied_policy")


class OverlayTests(unittest.TestCase):
    def test_rows_follow_the_column_slab_reader_protocol_with_utf16_spans(self) -> None:
        record = candidate(1, "𠀀KZ1 抗渗等级P8")
        harness = Harness(self, records=[record])
        harness.call({"fact_refs": [record["record_id"]]})
        rows = harness.services.overlay().read("drawing.candidate_resolve", {"project_ref": PROJECT})
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertTrue(row["assist_ref"].endswith(":value@1"))
        self.assertEqual(row["task_id"], "drawing.candidate_resolve")
        self.assertEqual(row["subject_ref"], record["record_id"])
        self.assertEqual(row["provenance"], "llm_assisted")
        self.assertEqual(row["value_text"], "P8")
        self.assertEqual(row["evidence_refs"], ["cad:84194:1A1"])
        self.assertTrue(row["dedup_key"].startswith("assist-dedup:"))
        stored = harness.stream()[0]["value"]["items"][0]["payload"]["value_span"]
        self.assertEqual(stored, [9, 11])  # code points
        self.assertEqual(row["value_span"], [10, 12])  # UTF-16: the astral char counts twice
        text = record["value"]["candidate"]["raw_text"]
        self.assertEqual(text.encode("utf-16-le")[2 * 10: 2 * 12].decode("utf-16-le"), "P8")
        self.assertEqual(
            harness.services.overlay().read(subject_refs=[record["record_id"]]), rows,
        )
        self.assertEqual(harness.services.overlay().read(subject_refs=["ground:other@1"]), ())

    def test_stale_and_foreign_proposals_are_hidden(self) -> None:
        record = candidate(1)
        harness = Harness(self, records=[record])
        harness.call({"fact_refs": [record["record_id"]]})
        overlay = harness.services.overlay()
        self.assertEqual(len(overlay.read("drawing.candidate_resolve", {})), 1)
        self.assertEqual(overlay.read("drawing.candidate_resolve", {"project_ref": "project:other"}), ())
        harness.index.add(candidate(1, "KZ1 抗渗等级P8（修订）", revision=2))
        self.assertEqual(overlay.read("drawing.candidate_resolve", {}), ())
        del harness.index.records[candidate(1, revision=2)["record_id"]]
        self.assertEqual(len(overlay.read("drawing.candidate_resolve", {})), 1)
        newer = fact_task(prompt_version="dcr-test-2")
        harness.registry.register(newer, scope="facts", routes=("test_extractor",), builder=fact_builder(newer), replace=True)
        self.assertEqual(overlay.read("drawing.candidate_resolve", {}), ())

    def test_a_newer_prompt_version_hides_proposals_with_unchanged_fingerprints(self) -> None:
        registry = AssistRegistry()
        registry.register(KeyedClauseTask(), scope="project", builder=clause_builder)
        harness = Harness(self, sheets=FakeSheets({"84194": [("5A1", "板厚120")]}), registry=registry)
        harness.call({"task": "structure.test_keyed"})
        self.assertEqual(harness.stream()[0]["value"]["assist"]["keyed_on"], "fingerprint")
        overlay = harness.services.overlay()
        self.assertEqual(len(overlay.read("structure.test_keyed", {})), 1)
        registry.register(KeyedClauseTaskV2(), scope="project", builder=clause_builder, replace=True)
        self.assertEqual(overlay.read("structure.test_keyed", {}), ())

    def test_switched_off_overlay_reads_nothing_and_says_so(self) -> None:
        record = candidate(1)
        harness = Harness(self, records=[record])
        harness.call({"fact_refs": [record["record_id"]]})
        harness.set_settings({"assist": {"enabled": False}})
        overlay = harness.services.overlay()
        self.assertFalse(overlay.enabled)
        self.assertEqual(overlay.read("drawing.candidate_resolve", {}), ())
        harness.set_settings({"assist": {"enabled": True, "tasks": {"drawing.candidate_resolve": False}}})
        self.assertTrue(overlay.enabled)
        self.assertEqual(overlay.read("drawing.candidate_resolve", {}), ())

    def test_drawing_scope_filter_and_dedup(self) -> None:
        sheets = FakeSheets({"84194": [("5A1", "抗渗等级P8")], "84195": [("6A1", "抗渗等级P8")]}, {"84195": "06/34"})
        harness = Harness(self, sheets=sheets)
        harness.call({"task": "drawing.note_value"})
        overlay = harness.services.overlay()
        rows = overlay.read("drawing.note_value", {"project_ref": PROJECT, "drawing_id": "06/34"})
        self.assertEqual([row["drawing_id"] for row in rows], ["84195"])
        self.assertEqual(rows[0]["subject_ref"], "cad:84195:6A1")
        self.assertEqual(len(overlay.read("drawing.note_value", {})), 2)

        clause = FakeSheets({"84194": [("5A1", "板厚120"), ("5A2", "板厚120")]})
        harness = Harness(self, sheets=clause, provider=ScriptedProvider(
            lambda request: {"items": [{"id": "q1", "value_text": "120"}, {"id": "q1", "value_text": "120"}]}
        ))
        harness.call({"task": "structure.test_clause"})
        self.assertEqual(len(harness.stream()[0]["value"]["items"]), 2)
        self.assertEqual(len(harness.services.overlay().read("structure.test_clause", {})), 1)

    def test_a_failing_builder_hides_its_task_and_is_reported(self) -> None:
        record = candidate(1)
        harness = Harness(self, records=[record])
        harness.call({"fact_refs": [record["record_id"]]})

        def broken(build):
            raise RuntimeError("sheet unreadable")

        harness.registry.register(fact_task(), scope="facts", routes=("test_extractor",), builder=broken, replace=True)
        overlay = harness.services.overlay()
        self.assertEqual(overlay.read("drawing.candidate_resolve", {}), ())
        self.assertIn("sheet unreadable", overlay.errors[0])

    def test_unreadable_stream_lines_are_not_proposals(self) -> None:
        book = ProposalBook(Path(tempfile.mkdtemp()) / "assist.jsonl")
        self.assertEqual(tuple(book.live("drawing.candidate_resolve")), ())
        self.assertIsNone(stored_proposal({"record_type": "Claim", "value": {"items": []}}))


WP_E_TASKS = "cdm_ir.disciplines.structure.extractors.readers.assist_tasks"


class RegistrationTests(unittest.TestCase):
    def test_task_modules_are_found_by_convention(self) -> None:
        modules = discover_task_modules()
        self.assertIn(WP_E_TASKS, modules)
        registry, errors = load_task_registry(modules)
        self.assertEqual(errors, ())
        self.assertTrue(set(registry.task_ids()) >= {"structure.level_alias", "structure.slab_note_clause"})

    def test_a_broken_module_is_reported_and_the_others_load(self) -> None:
        registry, errors = load_task_registry((WP_E_TASKS, "cdm_ir.no_such_assist_tasks"))
        self.assertIn("structure.level_alias", registry.task_ids())
        self.assertEqual(len(errors), 1)
        self.assertIn("cdm_ir.no_such_assist_tasks", errors[0])

    def test_discovery_skips_private_and_test_directories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for folder in ("readers", "_private", "tests", ".hidden", "deep/inner"):
                (root / folder).mkdir(parents=True)
                (root / folder / "assist_tasks.py").write_text("", encoding="utf-8")
            self.assertEqual(
                discover_task_modules(root, package="pkg"),
                ("pkg.deep.inner.assist_tasks", "pkg.readers.assist_tasks"),
            )


class RuntimeWiringTests(unittest.TestCase):
    def test_project_runtime_keeps_one_service_object_at_the_layout_paths(self) -> None:
        from cdm_ir.vnext.runtime import ProjectRuntime

        with tempfile.TemporaryDirectory() as tmp:
            runtime = ProjectRuntime.initialize(Path(tmp) / "project", "project:wiring")
            services = runtime.assist_services()
            self.assertIs(runtime.assist_services(), services)
            self.assertEqual(Path(services.proposals.store.path), runtime.layout.workspace_assist)
            self.assertEqual(runtime.layout.workspace_assist.relative_to(runtime.layout.root).as_posix(), "workspace/assist.jsonl")
            self.assertEqual(runtime.layout.assist_calls.relative_to(runtime.layout.root).as_posix(), "assist/calls.jsonl")
            self.assertEqual(services.audit_path, runtime.layout.assist_calls)
            self.assertEqual(services.jobs_path, runtime.layout.assist_jobs)
            self.assertEqual(runtime.layout.assist_jobs.relative_to(runtime.layout.root).as_posix(), "assist/jobs.jsonl")
            self.assertEqual(services.project_ref, runtime.project_ref)
            runtime.capability_registry()
            self.assertFalse(runtime.layout.workspace_assist.exists())
            self.assertFalse(runtime.layout.assist_jobs.exists())
            runtime.close()
            self.assertIsNone(services.jobs)

    def test_ports_pass_the_services_once_the_catalog_takes_them(self) -> None:
        from cdm_ir.vnext import ports

        services = object()
        self.assertEqual(ports._assist_kwargs(None), {})
        takes = "assist" in inspect.signature(ports.build_full_catalog).parameters
        self.assertEqual(ports._assist_kwargs(services), {"assist": services} if takes else {})

        def catalog_with_assist(registry, *, assist=None, **_kwargs):
            return registry

        with mock.patch.object(ports, "build_full_catalog", catalog_with_assist):
            self.assertEqual(ports._assist_kwargs(services), {"assist": services})


# --------------------------------------------------------------------------- background jobs


def answer_verbatim(request: AssistRequest) -> dict:
    """Takes each case's grade from its own evidence."""

    cases = prompt_input(request)["candidates"]["cases"]
    return {"task": request.task_id, "decisions": [
        {
            "case_id": case["case_id"], "option_id": "o1", "evidence_ids": ["e1"],
            "value_text": re.search(P_GRADE, json.dumps(case, ensure_ascii=False)).group(0), "value_from": "e1",
        }
        for case in cases
    ]}


def answer_or_abstain(request: AssistRequest) -> dict:
    """``answer_verbatim``, abstaining on the cases whose evidence names no grade."""

    cases = prompt_input(request)["candidates"]["cases"]
    return {"task": request.task_id, "decisions": [
        {"case_id": case["case_id"], "option_id": "o1", "evidence_ids": ["e1"], "value_text": found.group(0), "value_from": "e1"}
        for case in cases
        if (found := re.search(P_GRADE, json.dumps(case, ensure_ascii=False)))
    ]}


def sheets_with(grades: dict[str, str]) -> FakeSheets:
    return FakeSheets({drawing: [(f"1B{index}", f"说明1：抗渗等级{grade}")] for index, (drawing, grade) in enumerate(grades.items())})


class Hold:
    """Provider answers that wait until released (``only``: just the requests whose prompt holds it)."""

    def __init__(self, *, only: str | None = None) -> None:
        self.only = only
        self.sent = threading.Event()
        self.release = threading.Event()

    def __call__(self, request: AssistRequest):
        if self.only is None or self.only in request.prompt:
            self.sent.set()
            self.release.wait(10.0)
        return answer_verbatim(request)


def held(case: unittest.TestCase, *, only: str | None = None, **kwargs: Any) -> tuple[Harness, Hold]:
    hold = Hold(only=only)
    kwargs.setdefault("wait_cap_s", 0.05)
    harness = Harness(case, provider=ScriptedProvider(hold), **kwargs)
    case.addCleanup(hold.release.set)  # runs before the harness closes its services
    return harness, hold


def job_of(output: dict) -> dict:
    return output["data"]["assist"]["job"]


def until(predicate, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class BackgroundTests(unittest.TestCase):
    def test_submit_then_running_then_the_same_call_reads_the_result(self) -> None:
        records = [candidate(1), candidate(2)]
        refs = [record["record_id"] for record in records]
        harness, hold = held(self, records=records)
        first = harness.call({"fact_refs": refs})
        self.assertEqual(first["status"], "empty")
        assist = first["data"]["assist"]
        self.assertEqual(assist["status"], "running")
        self.assertIn(assist["job"]["state"], ("queued", "running"))
        self.assertEqual((assist["job"]["done"], assist["job"]["total"]), (0, 1))
        self.assertIn("eta_s", assist["job"])
        self.assertTrue(POLL_MIN_S <= assist["poll_after_s"] <= POLL_MAX_S)
        self.assertEqual({row["state"] for row in subjects(first).values()}, {"running"})
        self.assertIn("稍后用同样的参数再调", first["data"]["recovery_hint"])
        self.assertIn("期间可以先做别的", first["data"]["recovery_hint"])
        self.assertEqual(first["next_hints"][0]["args"], {"fact_refs": refs})
        self.assertIn("后台", first["summary"])
        self.assertLessEqual(host_rendered_bytes(first), RESPONSE_BUDGET)
        self.assertTrue(hold.sent.wait(5.0))

        polled = harness.call({"fact_refs": refs})
        self.assertEqual(polled["data"]["assist"]["status"], "running")
        self.assertEqual(job_of(polled)["job_id"], assist["job"]["job_id"])
        self.assertEqual(job_of(polled)["state"], "running")
        self.assertEqual(sum(1 for line in harness.journal() if line["state"] == "queued"), 1)

        hold.release.set()
        harness.services.jobs.wait([assist["job"]["job_id"]], 5.0)
        done = harness.call({"fact_refs": refs})
        self.assertEqual(done["status"], "ok")
        self.assertNotIn("poll_after_s", done["data"]["assist"])
        self.assertEqual([row["subject_ref"] for row in done["data"]["proposals"]], refs)
        self.assertEqual({row["state"] for row in subjects(done).values()}, {"proposed"})
        self.assertEqual(len(harness.provider.calls), 1)
        self.assertEqual([line["state"] for line in harness.journal()], ["queued", "running", "completed"])
        self.assertEqual(harness.journal()[-1]["origin"], ASSIST_RESOLVE_ID)

    def test_a_running_sweep_returns_what_is_done_and_names_what_runs(self) -> None:
        harness, hold = held(self, sheets=sheets_with({"84200": "P8", "84201": "P10", "84202": "P8"}), only="P10")
        harness.call({"task": "drawing.note_value"})
        self.assertTrue(until(lambda: len(harness.stream()) == 2))
        output = harness.call({"task": "drawing.note_value"})
        self.assertEqual(output["status"], "ok")
        self.assertEqual(output["data"]["assist"]["status"], "running")
        self.assertIn("poll_after_s", output["data"]["assist"])
        self.assertEqual({row["drawing_id"] for row in output["data"]["proposals"]}, {"84200", "84202"})
        running = [row for row in output["data"]["runs"] if row["status"] == "running"]
        self.assertEqual([row["drawing_id"] for row in running], ["84201"])
        self.assertTrue(any(warning.startswith("模型判读正在后台进行（") for warning in output["warnings"]))
        self.assertEqual(output["next_hints"][0]["args"], {"task": "drawing.note_value", "drawing_ids": ["84200", "84201", "84202"]})
        self.assertEqual(len(harness.provider.calls), 3)

    def test_one_job_per_unit_across_calls_sessions_and_services(self) -> None:
        sheets = sheets_of(1)
        harness, hold = held(self, sheets=sheets)
        first = harness.call({"task": "drawing.note_value"})
        explicit = harness.call({"task": "drawing.note_value", "drawing_ids": ["84200"]}, session="desktop:s2")
        twin = AssistServices(
            project_ref=PROJECT, proposals_path=harness.proposals_path, jobs_path=harness.jobs_path,
            project_settings_path=harness.settings_path, entities=sheets, index=harness.index,
            environ=harness.environ, provider=harness.provider, registry=harness.registry, wait_cap_s=0.05,
        )
        self.addCleanup(twin.close)
        catalog = CapabilityRegistry()
        spec = assist_resolve_spec()
        catalog.register(spec, executors(twin)[spec.capability_id])
        from_twin = call_through_runtime(catalog, {"task": "drawing.note_value", "drawing_ids": ["84200"]})
        self.assertIs(twin.jobs, harness.services.jobs)
        job_ids = {job_of(output)["job_id"] for output in (first, explicit, from_twin)}
        self.assertEqual(len(job_ids), 1)
        hold.release.set()
        harness.services.jobs.wait(list(job_ids), 5.0)
        self.assertEqual(len(harness.provider.calls), 1)
        self.assertEqual(len(harness.stream()), 1)

    def test_the_wait_is_bounded_by_the_call_window(self) -> None:
        clock = FakeClock()
        task = sheet_task()
        build = sheet_builder(task)

        def late_build(request):
            clock.now += ASSIST_RESOLVE_TIMEOUT_S * INTERNAL_DEADLINE_FRACTION - 0.2  # all but 0.2 s of the window
            return build(request)

        registry = AssistRegistry()
        registry.register(task, scope="drawing", builder=late_build)
        harness, hold = held(self, sheets=sheets_of(1), registry=registry, clock=clock, wait_cap_s=None)
        started = time.monotonic()
        output = harness.call({"task": "drawing.note_value", "drawing_ids": ["84200"]})
        elapsed = time.monotonic() - started
        self.assertEqual(output["data"]["assist"]["status"], "running")
        self.assertGreaterEqual(elapsed, 0.15)
        self.assertLess(elapsed, 3.0)

    def test_a_session_waits_for_jobs_at_most_its_wait_quota(self) -> None:
        with mock.patch("cdm_ir.capabilities.assist_support.SESSION_MAX_WAIT_S", 0.3):
            harness, hold = held(self, sheets=sheets_of(1), wait_cap_s=None)
            started = time.monotonic()
            first = harness.call({"task": "drawing.note_value"})
            waited = time.monotonic() - started
            started = time.monotonic()
            second = harness.call({"task": "drawing.note_value"})
            again = time.monotonic() - started
            other = harness.call({"task": "drawing.note_value"}, session="desktop:s2")
        self.assertEqual([first["data"]["assist"]["status"], second["data"]["assist"]["status"]], ["running"] * 2)
        self.assertGreaterEqual(waited, 0.25)
        self.assertLess(again, 0.25)
        used = harness.services.session_waits("desktop:s1").snapshot()
        self.assertAlmostEqual(used["seconds_used"], 0.3, delta=0.1)
        self.assertEqual(used["seconds_reserved"], 0.0)
        self.assertEqual(job_of(other)["job_id"], job_of(first)["job_id"])

    def test_a_failed_job_cools_down_before_it_is_asked_again(self) -> None:
        wall = [1_000_000.0]
        record = candidate(1)
        ref = record["record_id"]
        harness = Harness(
            self, records=[record], provider=ScriptedProvider(lambda request: "not json"), wall_clock=lambda: wall[0],
        )
        first = harness.call({"fact_refs": [ref]})
        self.assertEqual(first["data"]["assist"]["status"], "invalid_output")
        again = harness.call({"fact_refs": [ref]})
        self.assertEqual(len(harness.provider.calls), 1)
        self.assertEqual(again["data"]["assist"]["status"], "invalid_output")
        row = subjects(again)[ref]
        self.assertEqual((row["state"], row["reason"], row["answered_before"]), ("dropped", "invalid_output", True))
        self.assertIn("没有通过代码核对", again["data"]["recovery_hint"])
        self.assertNotIn("poll_after_s", again["data"]["assist"])
        wall[0] += FAILURE_COOLDOWN_S
        harness.call({"fact_refs": [ref]})
        self.assertEqual(len(harness.provider.calls), 2)

    def test_a_job_that_sent_nothing_is_asked_again_at_once(self) -> None:
        provider = ScriptedProvider(answer_with())
        provider.available = lambda: False
        record = candidate(1)
        harness = Harness(self, records=[record], provider=provider)
        first = harness.call({"fact_refs": [record["record_id"]]})
        self.assertEqual((first["data"]["assist"]["status"], first["data"]["assist"]["reason"]), ("unavailable", "provider_not_ready"))
        self.assertIn("模型服务暂不可用", first["data"]["recovery_hint"])
        provider.available = lambda: True
        second = harness.call({"fact_refs": [record["record_id"]]})
        self.assertEqual(second["status"], "ok")
        self.assertEqual(len(provider.calls), 1)

    def test_after_a_restart_stored_results_are_read_and_unfinished_units_run_again(self) -> None:
        harness, hold = held(self, sheets=sheets_with({"84200": "P8", "84201": "P10"}), only="P10")
        harness.call({"task": "drawing.note_value"})
        self.assertTrue(until(lambda: len(harness.stream()) == 1))
        self.assertTrue(hold.sent.wait(5.0))
        services = harness.restart()  # closing stops the job still running
        states = {(line["scope"].get("drawing_id"), line["state"]) for line in harness.journal()}
        self.assertIn(("84200", "completed"), states)
        self.assertIn(("84201", "interrupted"), states)
        self.assertEqual(len(harness.provider.calls), 2)

        output = harness.call({"task": "drawing.note_value"})
        self.assertEqual([row["drawing_id"] for row in output["data"]["proposals"]], ["84200"])
        self.assertTrue(output["data"]["proposals"][0]["unchanged"])
        self.assertEqual([row["drawing_id"] for row in output["data"]["runs"] if row["status"] == "running"], ["84201"])
        self.assertTrue(until(lambda: len(harness.provider.calls) == 3))
        hold.release.set()
        services.jobs.wait([job_of(output)["job_id"]], 5.0)
        done = harness.call({"task": "drawing.note_value"})
        self.assertEqual({row["drawing_id"] for row in done["data"]["proposals"]}, {"84200", "84201"})
        self.assertEqual(len(harness.provider.calls), 3)

    def test_closing_stops_jobs_and_their_threads(self) -> None:
        harness, hold = held(self, sheets=sheets_of(1))
        output = harness.call({"task": "drawing.note_value"})
        self.assertTrue(hold.sent.wait(5.0))
        jobs = harness.services.jobs
        workers = set(jobs._threads)
        started = time.monotonic()
        harness.services.close()
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertTrue(jobs.closed)
        self.assertFalse(any(thread.is_alive() for thread in workers))
        ended = jobs.get(job_of(output)["job_id"])
        self.assertEqual((ended.state, ended.reason), ("interrupted", "stopped"))
        self.assertIsNone(harness.services.jobs)
        harness.services.close()
        after = harness.call({"task": "drawing.note_value"})  # no background: the call's own window
        self.assertEqual(
            (after["data"]["assist"]["status"], after["data"]["assist"]["reason"]),
            ("unavailable", "budget_too_small_for_level"),
        )

    def test_poll_after_s_is_present_exactly_when_the_same_call_should_be_made_again(self) -> None:
        harness, hold = held(self, sheets=sheets_of(5))
        with mock.patch.object(assist_tools, "MAX_MODEL_CALLS", 3):
            running = harness.call({"task": "drawing.note_value"})
            self.assertGreaterEqual(running["data"]["assist"]["poll_after_s"], POLL_MIN_S)
            self.assertEqual(running["data"]["pending"]["reason"], "max_calls")
            hold.release.set()
            self.assertTrue(until(lambda: len(harness.stream()) == 3))
            harness.services.wait_cap_s = 5.0
            finished = harness.call({"task": "drawing.note_value"})
        self.assertEqual(len(harness.stream()), 5)
        self.assertEqual(finished["data"]["assist"]["status"], "completed")
        self.assertNotIn("poll_after_s", finished["data"]["assist"])
        missing = harness.call({"task": "drawing.note_value", "drawing_ids": ["99999"]})
        self.assertEqual(missing["status"], "error")
        self.assertNotIn("assist", missing.get("data") or {})


class UnitLifecycleTests(unittest.TestCase):
    """When a unit is read back, waited for, cooled down or asked again."""

    def test_a_completed_unit_stays_answered_however_long_ago(self) -> None:
        wall = [1_000_000.0]
        harness = Harness(self, sheets=sheets_of(1), wall_clock=lambda: wall[0])
        self.assertEqual(harness.call({"task": "drawing.note_value"})["status"], "ok")
        wall[0] += 10 * FAILURE_COOLDOWN_S
        again = harness.call({"task": "drawing.note_value"})
        self.assertEqual(again["data"]["runs"][0]["reason"], "answered_before")
        harness.restart()
        again = harness.call({"task": "drawing.note_value"})
        self.assertEqual(again["data"]["runs"][0]["reason"], "answered_before")
        self.assertEqual(len(harness.provider.calls), 1)

    def test_stored_proposals_are_read_back_without_a_journal(self) -> None:
        harness = Harness(self, sheets=sheets_of(1))
        self.assertEqual(harness.call({"task": "drawing.note_value"})["status"], "ok")
        harness.services.close()
        harness.jobs_path.unlink()  # lost, or the proposals came from a synchronous run
        harness.restart()
        again = harness.call({"task": "drawing.note_value"})
        self.assertEqual(again["data"]["runs"][0]["reason"], "answered_before")
        self.assertTrue(again["data"]["proposals"][0]["unchanged"])
        self.assertEqual(len(harness.provider.calls), 1)

    def test_a_reimport_that_adds_a_note_asks_it_and_pays_for_it_alone(self) -> None:
        sheets = FakeSheets({"84200": [("1B0", "说明1：抗渗等级P8"), ("2B0", "说明2：抗渗等级P10")]})
        harness = Harness(
            self, sheets=sheets, registry=sheet_registry(max_cases_per_call=1), provider=ScriptedProvider(answer_verbatim),
            cache=True, wait_cap_s=5.0,
        )
        arguments = {"task": "drawing.note_value", "drawing_ids": ["84200"]}
        with mock.patch("cdm_ir.capabilities.assist_background.SWITCH_CHECK_S", 0.0):
            first = harness.call(arguments)
            sheets.sheets["84200"].append(("3B0", "说明3：抗渗等级P12"))
            again = harness.call(arguments)
            ledger = harness.services.background.ledger()
        self.assertEqual(sorted(row["answer"]["value_text"] for row in first["data"]["proposals"]), ["P10", "P8"])
        self.assertEqual(again["data"]["assist"]["status"], "completed")
        self.assertEqual(sorted(row["answer"]["value_text"] for row in again["data"]["proposals"]), ["P10", "P12", "P8"])
        self.assertEqual(len(harness.provider.calls), 3)  # the unchanged notes come from the LLM cache
        self.assertEqual(harness.services.jobs.charged(ledger), 1)  # and count against no budget
        harness.restart()
        self.assertEqual(harness.call(arguments)["data"]["runs"][0]["reason"], "answered_before")
        self.assertEqual(len(harness.provider.calls), 3)

    def test_answered_means_the_overlay_shows_it(self) -> None:
        """The job basis covers the fingerprints the overlay keeps proposals by: a change of an
        input the items are checked against asks the unit again (from the LLM cache, the prompt
        being the same) and the overlay shows the new proposal; a reader version or an input
        the items do not depend on leaves both as they were."""

        task = HiddenInputClauseTask()
        registry = AssistRegistry()
        registry.register(task, scope="project", builder=clause_builder)
        harness = Harness(self, sheets=FakeSheets({"84194": [("5A1", "板厚120")]}), registry=registry, cache=True, wait_cap_s=5.0)
        arguments = {"task": task.task_id}

        def shown() -> int:
            return len(harness.services.overlay().read(task.task_id, {}))

        harness.call(arguments)
        self.assertEqual((shown(), len(harness.provider.calls), len(harness.stream())), (1, 1, 1))
        for label, change, asked in (
            ("reader version", {"reader_version": "readers/2"}, False),
            ("unrelated input", {"elsewhere": "y"}, False),
            ("related input", {"checked_against": "b"}, True),
            ("reader version again", {"reader_version": "readers/3"}, False),
        ):
            with self.subTest(label):
                stored = len(harness.stream())
                task.inputs.update(change)
                again = harness.call(arguments)
                self.assertEqual(again["data"]["runs"][0].get("reason") == "answered_before", not asked)
                self.assertEqual(len(harness.stream()) - stored, 1 if asked else 0)
                self.assertEqual(shown(), 1)
        self.assertEqual(len(harness.provider.calls), 1)

    def test_a_reimport_that_changes_the_note_left_unanswered_asks_it_again(self) -> None:
        sheets = FakeSheets({"84200": [("1B0", "说明1：抗渗等级见总说明"), ("2B0", "说明2：抗渗等级P8")]})
        harness = Harness(
            self, sheets=sheets, registry=sheet_registry(max_cases_per_call=1), provider=ScriptedProvider(answer_or_abstain),
            cache=True, wait_cap_s=5.0,
        )
        arguments = {"task": "drawing.note_value", "drawing_ids": ["84200"]}
        first = harness.call(arguments)
        self.assertEqual([row["answer"]["value_text"] for row in first["data"]["proposals"]], ["P8"])
        sheets.sheets["84200"][0] = ("1B0", "说明1：抗渗等级P10")
        again = harness.call(arguments)
        self.assertEqual(sorted(row["answer"]["value_text"] for row in again["data"]["proposals"]), ["P10", "P8"])
        self.assertEqual(len(harness.provider.calls), 3)

    def test_a_reimport_that_drops_a_note_leaves_the_rest_answered_its_abstention_included(self) -> None:
        sheets = FakeSheets({"84200": [
            ("1B0", "说明1：抗渗等级见总说明"), ("2B0", "说明2：抗渗等级P8"), ("3B0", "说明3：抗渗等级P10"),
        ]})
        harness = Harness(
            self, sheets=sheets, registry=sheet_registry(max_cases_per_call=1), provider=ScriptedProvider(answer_or_abstain),
            wait_cap_s=5.0,
        )
        arguments = {"task": "drawing.note_value", "drawing_ids": ["84200"]}
        first = harness.call(arguments)
        self.assertEqual(sorted(row["answer"]["value_text"] for row in first["data"]["proposals"]), ["P10", "P8"])
        del sheets.sheets["84200"][2]
        again = harness.call(arguments)
        self.assertEqual(again["data"]["runs"][0]["reason"], "answered_before")
        self.assertEqual([row["answer"]["value_text"] for row in again["data"]["proposals"]], ["P8"])
        self.assertEqual(len(harness.provider.calls), 3)

    def test_a_run_whose_proposals_were_not_stored_is_asked_again_after_the_cooldown(self) -> None:
        wall = [1_000_000.0]
        record = candidate(1)
        ref = record["record_id"]
        harness = Harness(self, records=[record], wall_clock=lambda: wall[0])
        with mock.patch.object(ProposalBook, "write", side_effect=OSError("disk full")):
            first = harness.call({"fact_refs": [ref]})
        self.assertIn("提案已核对但未能存入工作区，本次未返回。", first["warnings"])
        self.assertEqual(harness.stream(), [])
        ended = harness.journal()[-1]
        self.assertEqual((ended["state"], ended["detail"]["status"]), ("failed", "completed"))
        cooling = harness.call({"fact_refs": [ref]})
        self.assertEqual(len(harness.provider.calls), 1)
        self.assertEqual((subjects(cooling)[ref]["state"], subjects(cooling)[ref]["reason"]), ("not_run", "store_failed"))
        self.assertIn("未能存入工作区", cooling["data"]["recovery_hint"])
        wall[0] += FAILURE_COOLDOWN_S
        again = harness.call({"fact_refs": [ref]})
        self.assertEqual(again["status"], "ok")
        self.assertEqual(len(harness.provider.calls), 2)

    def test_a_queued_job_checks_the_switches_when_it_starts(self) -> None:
        harness, hold = held(self, sheets=sheets_of(3), job_workers=2)
        output = harness.call({"task": "drawing.note_value"})
        ids = [row["job"]["job_id"] for row in output["data"]["runs"] if row["status"] == "running"]
        self.assertEqual(len(ids), 3)
        self.assertTrue(until(lambda: len(harness.provider.calls) == 2))  # two workers, the third queued
        harness.set_settings({"assist": {"enabled": False}})
        hold.release.set()
        ended = harness.services.jobs.wait(ids, 5.0)
        self.assertEqual(sorted(view.state for view in ended), ["completed", "completed", "failed"])
        self.assertEqual([view.detail["status"] for view in ended if view.state == "failed"], ["disabled"])
        self.assertEqual(len(harness.provider.calls), 2)

    def test_polling_a_running_job_is_not_counted_against_the_session(self) -> None:
        settings = {"assist": {"enabled": True, "max_calls_per_session": 1}}
        harness, _hold = held(self, sheets=sheets_of(1), settings=settings)
        for _ in range(4):
            self.assertEqual(harness.call({"task": "drawing.note_value"})["data"]["assist"]["status"], "running")
        self.assertEqual(harness.services.session_waits("desktop:s1").snapshot()["tool_calls"], 1)

    def test_poll_after_s_stays_within_its_bounds(self) -> None:
        clock = FakeClock()
        harness, hold = held(self, sheets=sheets_of(1), clock=clock)
        first = harness.call({"task": "drawing.note_value"})
        self.assertEqual(first["data"]["assist"]["poll_after_s"], 115)  # one request at max, typically
        self.assertTrue(hold.sent.wait(5.0))
        clock.now += 1_000.0  # far past its typical time: the ETA bottoms out
        self.assertEqual(harness.call({"task": "drawing.note_value"})["data"]["assist"]["poll_after_s"], POLL_MIN_S)
        harness, _hold = held(self, sheets=sheets_of(5), clock=FakeClock(), job_workers=2)
        queued = harness.call({"task": "drawing.note_value"})  # two run, three wait behind them
        self.assertEqual(queued["data"]["assist"]["poll_after_s"], POLL_MAX_S)

    def test_jobs_closed_while_a_call_waits_read_as_interrupted(self) -> None:
        harness, hold = held(self, sheets=sheets_of(3), wait_cap_s=5.0, job_workers=2)
        result: dict[str, Any] = {}
        caller = threading.Thread(target=lambda: result.update(output=harness.call({"task": "drawing.note_value"})))
        caller.start()
        self.assertTrue(until(lambda: sum(1 for line in harness.journal() if line["state"] == "queued") == 3))
        self.assertTrue(until(lambda: len(harness.provider.calls) == 2))
        harness.services.jobs.close(0.5)  # two running jobs stop, the queued one never starts
        caller.join(10.0)
        self.assertFalse(caller.is_alive())
        runs = result["output"]["data"]["runs"]
        self.assertEqual(len(runs), 3)
        self.assertEqual({(row["status"], row.get("reason")) for row in runs}, {("timeout", "stopped")})
        self.assertIn("超时或被中断", result["output"]["data"]["recovery_hint"])

    def test_a_table_closed_before_the_call_waits_still_reports_its_jobs(self) -> None:
        harness, _hold = held(self, sheets=sheets_of(1), wait_cap_s=5.0)
        original = AssistBackground.submit

        def submit_then_close(background, unit, **kwargs):
            submitted = original(background, unit, **kwargs)
            background.services.jobs.close(0.5)  # the bridge shuts down between submitting and waiting
            return submitted

        with mock.patch.object(AssistBackground, "submit", submit_then_close):
            output = harness.call({"task": "drawing.note_value"})
        self.assertEqual([(row["status"], row.get("reason")) for row in output["data"]["runs"]], [("timeout", "stopped")])
        self.assertNotIn("poll_after_s", output["data"]["assist"])

    def test_a_job_stopped_before_its_first_request_reads_as_stopped(self) -> None:
        harness = Harness(self, sheets=sheets_of(1), wait_cap_s=5.0)
        with mock.patch.object(JobControl, "stopped", return_value=True):  # its table closing as it starts
            output = harness.call({"task": "drawing.note_value"})
        self.assertEqual([(row["status"], row.get("reason")) for row in output["data"]["runs"]], [("timeout", "stopped")])
        ended = harness.journal()[-1]
        self.assertEqual((ended["state"], ended["detail"]["status"]), ("interrupted", "timeout"))
        self.assertEqual(harness.provider.calls, [])

    def test_a_drawing_whose_last_job_failed_does_not_stop_the_others(self) -> None:
        def answer(request: AssistRequest):
            return answer_verbatim(request) if "P10" in request.prompt else RuntimeError("model down")

        harness = Harness(self, sheets=sheets_with({"84200": "P8", "84201": "P10"}), provider=ScriptedProvider(answer))
        first = harness.call({"task": "drawing.note_value"})
        self.assertEqual([row["drawing_id"] for row in first["data"]["proposals"]], ["84201"])
        again = harness.call({"task": "drawing.note_value"})  # 84200 cools down, 84201 is read back
        self.assertEqual(len(harness.provider.calls), 2)
        self.assertEqual([row["drawing_id"] for row in again["data"]["proposals"]], ["84201"])
        self.assertEqual(
            [(row["drawing_id"], row["status"]) for row in again["data"]["runs"]],
            [("84200", "unavailable"), ("84201", "completed")],
        )
        self.assertNotIn("pending", again["data"])


def sheet_registry(**overrides: Any) -> AssistRegistry:
    task = sheet_task(**overrides)
    registry = AssistRegistry()
    registry.register(task, scope="drawing", builder=sheet_builder(task))
    return registry


class SessionWaitTests(unittest.TestCase):
    """Polling is free only while the session may still wait; after that no result asks
    for the same call again, so the bridge's repeat guard ends the loop. The waits here
    are real (``tests/test_assist_poll_guard.py`` spends the quota by hand)."""

    def test_once_the_wait_quota_is_spent_the_third_identical_call_is_refused(self) -> None:
        from cdm_ir.capabilities.envelope import from_executor_payload
        from cdm_ir.vnext.desktop_bridge.tool_invoke import InvokeRepeatGuard, signature

        guard = InvokeRepeatGuard()
        arguments = {"task": "drawing.note_value", "drawing_ids": ["84200"]}
        key = signature(ASSIST_RESOLVE_ID, arguments, drawing="84200")
        results: list[dict | None] = []
        with mock.patch("cdm_ir.capabilities.assist_support.SESSION_MAX_WAIT_S", 0.3):
            harness, _hold = held(self, sheets=sheets_of(1), wait_cap_s=0.1)
            for _ in range(6):
                if guard.is_repeated("desktop:s1", key):
                    results.append(None)
                    continue
                result = from_executor_payload(ASSIST_RESOLVE_ID, harness.call(arguments), arguments=arguments)
                guard.note_result("desktop:s1", key, result)
                results.append(result)
        self.assertEqual([result is None for result in results], [False] * 4 + [True] * 2)
        self.assertEqual([result["data"]["assist"].get("poll_after_s") for result in results[:4]], [115, 115, None, None])
        for result in results[:2]:
            self.assertEqual([hint["args"] for hint in result["next_hints"]], [arguments])
        for result in results[2:4]:  # the third call spent the last of the 0.3 s
            self.assertEqual(result["data"]["assist"]["status"], "running")
            self.assertEqual(result.get("next_hints") or [], [])
            self.assertIn("等待额度已用完", result["data"]["recovery_hint"])
            self.assertIn("不要再调本工具", result["data"]["recovery_hint"])
        self.assertEqual(len(harness.provider.calls), 1)

    def test_drawings_left_get_no_continue_hint_once_the_session_cannot_wait(self) -> None:
        with mock.patch("cdm_ir.capabilities.assist_support.SESSION_MAX_WAIT_S", 0.1), \
                mock.patch.object(assist_tools, "MAX_MODEL_CALLS", 3):
            harness, _hold = held(self, sheets=sheets_of(5), wait_cap_s=None)
            output = harness.call({"task": "drawing.note_value"})
        self.assertEqual(output["data"]["pending"]["reason"], "max_calls")
        self.assertNotIn("poll_after_s", output["data"]["assist"])
        self.assertEqual(output.get("next_hints") or [], [])
        self.assertIn(
            f"还有 2 张图本次未处理：本次调用可发的模型请求已用完；{STOP}", output["warnings"],
        )

    def test_poll_after_s_rounds_the_eta_up(self) -> None:
        with mock.patch.dict("cdm_ir.capabilities.assist_background.TYPICAL_CALL_S", {"max": 74.5}):
            harness, _hold = held(self, sheets=sheets_of(1), clock=FakeClock())
            output = harness.call({"task": "drawing.note_value"})
        self.assertEqual(output["data"]["assist"]["poll_after_s"], 75)

    def test_a_first_eta_counts_the_waves_of_requests(self) -> None:
        harness = Harness(self, sheets=sheets_of(1))
        background = harness.services.background
        unit = background.unit(harness.registry.find("drawing.note_value"), "drawing", drawing_id="84200")
        with mock.patch.object(AssistJobs, "submit", autospec=True, return_value=(None, False)) as submit:
            for planned, waves in ((1, 1), (4, 1), (5, 2), (9, 3)):
                background.submit(unit, planned=planned)
                self.assertEqual(submit.call_args.kwargs["typical_s"], waves * TYPICAL_CALL_S["max"], planned)
        records = [candidate(number) for number in range(1, 6)]
        harness, _hold = held(
            self, records=records, registry=task_registry(fact=fact_task(max_cases_per_call=1)), clock=FakeClock(),
        )
        output = harness.call({"fact_refs": [record["record_id"] for record in records]})
        self.assertEqual((job_of(output)["total"], job_of(output)["eta_s"]), (5, 230))  # five requests, four at a time
        self.assertEqual(output["data"]["assist"]["poll_after_s"], 230)


class UnsettledItemTests(unittest.TestCase):
    """Items whose batch came back unusable were asked, not answered (design §5.4)."""

    def test_they_cool_down_with_their_reason_and_are_asked_again_after_it(self) -> None:
        wall = [1_000_000.0]
        records = [candidate(1), candidate(2)]
        refs = [record["record_id"] for record in records]
        broken = [True]

        def answer(request: AssistRequest):
            return "not json" if broken[0] and "KZ2" in request.prompt else answer_verbatim(request)

        harness = Harness(
            self, records=records, registry=task_registry(fact=fact_task(max_cases_per_call=1)),
            provider=ScriptedProvider(answer), wall_clock=lambda: wall[0], wait_cap_s=5.0,
        )
        first = harness.call({"fact_refs": refs})
        self.assertEqual(first["data"]["assist"]["status"], "partial")
        self.assertEqual(subjects(first)[refs[1]]["state"], "dropped")
        [ended] = [line for line in harness.journal() if line["state"] == "partial"]
        self.assertEqual((len(ended["answered"]), list(ended["unsettled"].values())), (1, ["invalid_output"]))
        self.assertFalse(set(ended["answered"]) & set(ended["unsettled"]))

        for restarted in (False, True):
            if restarted:
                harness.restart()
            again = harness.call({"fact_refs": refs})
            row = subjects(again)[refs[1]]
            self.assertEqual((row["state"], row["reason"], row["answered_before"]), ("dropped", "invalid_output", True))
            self.assertEqual(subjects(again)[refs[0]]["state"], "proposed")
            self.assertEqual(len(harness.provider.calls), 2)

        wall[0] += FAILURE_COOLDOWN_S
        broken[0] = False
        later = harness.call({"fact_refs": refs})
        self.assertEqual(len(harness.provider.calls), 3)
        self.assertEqual({row["state"] for row in subjects(later).values()}, {"proposed"})
        wall[0] += 10 * FAILURE_COOLDOWN_S  # settled now, however long ago
        harness.call({"fact_refs": refs})
        self.assertEqual(len(harness.provider.calls), 3)

    def test_after_a_wholly_unusable_run_no_set_of_its_refs_is_asked_within_the_cooldown(self) -> None:
        wall = [1_000_000.0]
        records = [candidate(1), candidate(2)]
        refs = [record["record_id"] for record in records]
        harness = Harness(
            self, records=records, registry=task_registry(fact=fact_task(max_cases_per_call=1)),
            provider=ScriptedProvider(lambda request: "not json"), wall_clock=lambda: wall[0], wait_cap_s=5.0,
        )
        first = harness.call({"fact_refs": refs})
        self.assertEqual(first["data"]["assist"]["status"], "invalid_output")
        [ended] = [line for line in harness.journal() if line["state"] == "failed"]
        self.assertEqual((ended["answered"], sorted(ended["unsettled"].values())), ({}, ["invalid_output"] * 2))

        wall[0] += 60
        for restarted in (False, True):
            if restarted:
                harness.restart()
            one = harness.call({"fact_refs": [refs[1]]})
            row = subjects(one)[refs[1]]
            self.assertEqual((row["state"], row["reason"], row["answered_before"]), ("dropped", "invalid_output", True))
            self.assertEqual(one["data"]["assist"]["status"], "invalid_output")
            self.assertIn("没有通过代码核对", one["data"]["recovery_hint"])
            self.assertNotIn("poll_after_s", one["data"]["assist"])
            self.assertEqual(len(harness.provider.calls), 2)

        wall[0] += FAILURE_COOLDOWN_S
        harness.call({"fact_refs": [refs[1]]})
        self.assertEqual(len(harness.provider.calls), 3)

    def test_a_job_switched_off_keeps_the_entries_it_got_no_answer_for_cooling(self) -> None:
        record = candidate(1)
        harness = Harness(self, records=[record], wait_cap_s=5.0)
        entry = harness.registry.find("drawing.candidate_resolve")
        unit = harness.services.background.unit(entry, "facts", records=[record])
        [fingerprint] = expected_fingerprints(entry.task, unit.candidates)

        def run_unit(_background, _unit, budget, **_kwargs) -> UnitRun:
            harness.set_settings({"assist": {"enabled": False}})
            self.assertTrue(budget.stop())  # switched off after its batch came back unusable
            return UnitRun("invalid_output", "malformed_response", calls=1, unsettled={fingerprint: "invalid_output"})

        with mock.patch.object(AssistBackground, "run_unit", autospec=True, side_effect=run_unit):
            harness.call({"fact_refs": [record["record_id"]]})
        ended = harness.journal()[-1]
        self.assertEqual(
            (ended["state"], ended["reason"], ended["unsettled"]),
            ("interrupted", "project_disabled", {fingerprint: "invalid_output"}),
        )
        harness.set_settings(ON)
        row = subjects(harness.call({"fact_refs": [record["record_id"]]}))[record["record_id"]]
        self.assertEqual((row["state"], row["reason"]), ("dropped", "invalid_output"))
        self.assertEqual(harness.provider.calls, [])


class StopRuleTests(unittest.TestCase):
    """A running job sends nothing more once assist is switched off or its drawing is
    imported again (cross-sheet design: 项目关闭辅助，或图纸重新入库)."""

    def running(self, **kwargs: Any) -> tuple[Harness, Hold, str]:
        harness, hold = held(self, sheets=sheets_of(1, lines=6), registry=sheet_registry(max_cases_per_call=1), **kwargs)
        output = harness.call({"task": "drawing.note_value"})
        self.assertTrue(until(lambda: len(harness.provider.calls) == 4))  # four at a time, two to go
        return harness, hold, job_of(output)["job_id"]

    def test_switching_the_project_off_stops_a_job_before_its_next_request(self) -> None:
        harness, hold, job_id = self.running()
        harness.set_settings({"assist": {"enabled": False}})
        hold.release.set()  # the four come back at once: the fifth is not sent
        [ended] = harness.services.jobs.wait([job_id], 5.0)
        self.assertEqual((ended.state, ended.reason), ("interrupted", "project_disabled"))
        self.assertEqual(len(harness.provider.calls), 4)
        self.assertEqual(harness.call({"task": "drawing.note_value"})["data"]["assist"]["status"], "disabled")
        harness.set_settings(ON)
        harness.call({"task": "drawing.note_value"})  # switched on again: asked again at once
        self.assertTrue(until(lambda: len(harness.provider.calls) == 10))

    def test_a_reimport_or_the_environment_switch_stops_a_job_within_the_check_interval(self) -> None:
        for change, reason in (("reimport", DRAWINGS_CHANGED), ("environment", "assist_off")):
            with self.subTest(change), mock.patch("cdm_ir.capabilities.assist_background.SWITCH_CHECK_S", 0.2):
                harness, hold, job_id = self.running()
                if change == "reimport":
                    harness.sheets.sheets["84200"] = [(handle, text.replace("P8", "P10")) for handle, text in harness.sheets.sheets["84200"]]
                else:
                    harness.environ["CDM_IR_ASSIST"] = ""
                [ended] = harness.services.jobs.wait([job_id], 5.0)  # the requests in flight are still held
                self.assertEqual((ended.state, ended.reason), ("interrupted", reason))
                hold.release.set()
                self.assertEqual(len(harness.provider.calls), 4)
                if change == "reimport":  # the new drawing is asked again in full
                    harness.call({"task": "drawing.note_value"})
                    self.assertTrue(until(lambda: len(harness.provider.calls) == 10))
                    harness.services.wait_cap_s = 5.0
                    done = harness.call({"task": "drawing.note_value"})
                    self.assertEqual([row["answer"]["value_text"] for row in done["data"]["proposals"]], ["P10"] * 6)

    def test_another_drawing_imported_again_does_not_stop_this_one(self) -> None:
        with mock.patch("cdm_ir.capabilities.assist_background.SWITCH_CHECK_S", 0.2):
            harness, hold = held(self, sheets=sheets_of(2, lines=6), registry=sheet_registry(max_cases_per_call=1))
            output = harness.call({"task": "drawing.note_value", "drawing_ids": ["84200"]})
            self.assertTrue(until(lambda: len(harness.provider.calls) == 4))
            other = harness.sheets.sheets["84201"]
            harness.sheets.sheets["84201"] = [(handle, text.replace("P8", "P10")) for handle, text in other]
            time.sleep(0.6)  # three check intervals
            self.assertTrue(harness.services.jobs.get(job_of(output)["job_id"]).active)
            hold.release.set()
            [ended] = harness.services.jobs.wait([job_of(output)["job_id"]], 5.0)
        self.assertEqual((ended.state, ended.reason, ended.calls), ("completed", None, 6))

    def test_a_job_stopped_by_a_reimport_reads_as_timed_out_not_as_switched_off(self) -> None:
        box: dict[str, Any] = {}
        with mock.patch("cdm_ir.capabilities.assist_background.SWITCH_CHECK_S", 0.2):
            harness, _hold = held(
                self, sheets=sheets_of(1, lines=6), registry=sheet_registry(max_cases_per_call=1), wait_cap_s=5.0,
            )
            caller = threading.Thread(target=lambda: box.update(output=harness.call({"task": "drawing.note_value"})))
            caller.start()
            self.assertTrue(until(lambda: len(harness.provider.calls) == 4))
            lines = harness.sheets.sheets["84200"]
            harness.sheets.sheets["84200"] = [(handle, text.replace("P8", "P10")) for handle, text in lines]
            caller.join(5.0)
        output = box["output"]
        self.assertEqual([(row["status"], row.get("reason")) for row in output["data"]["runs"]], [("timeout", DRAWINGS_CHANGED)])
        self.assertIn("图纸已重新入库", output["data"]["recovery_hint"])
        ended = harness.journal()[-1]
        self.assertEqual((ended["state"], ended["reason"], ended["detail"]["status"]), ("interrupted", DRAWINGS_CHANGED, "timeout"))
        self.assertEqual(len(harness.provider.calls), 4)

    def test_the_switches_and_the_drawings_are_read_at_most_once_a_check_interval(self) -> None:
        reads: list[float] = []
        polls: list[float] = []
        stop_reason, poll = AssistBackground.stop_reason, _JobStop.__call__

        def counted_read(background, unit, inputs):
            reads.append(time.monotonic())
            return stop_reason(background, unit, inputs)

        def counted_poll(stop):
            polls.append(time.monotonic())
            return poll(stop)

        with mock.patch.object(AssistBackground, "stop_reason", counted_read), \
                mock.patch.object(_JobStop, "__call__", counted_poll):
            harness, hold = held(self, sheets=sheets_of(1))
            harness.call({"task": "drawing.note_value"})
            self.assertTrue(hold.sent.wait(5.0))
            self.assertTrue(until(lambda: len(reads) >= 2))
        self.assertGreaterEqual(reads[1] - reads[0], SWITCH_CHECK_S - 0.05)
        self.assertGreaterEqual(sum(1 for at in polls if reads[0] < at < reads[1]), 2)


class ProjectBudgetTests(unittest.TestCase):
    """At most ``PROJECT_MAX_CALLS`` background requests per version of the drawings (3 here)."""

    def setUp(self) -> None:
        patcher = mock.patch("cdm_ir.capabilities.assist_background.PROJECT_MAX_CALLS", 3)
        patcher.start()
        self.addCleanup(patcher.stop)

    def harness(self, sheets: FakeSheets, **kwargs: Any) -> Harness:
        kwargs.setdefault("wait_cap_s", 5.0)
        return Harness(self, sheets=sheets, registry=sheet_registry(max_cases_per_call=1), **kwargs)

    def charges(self, harness: Harness) -> list[dict]:
        path = harness.jobs_path.parent / "budget.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_a_job_stops_at_the_budget_and_no_unit_is_submitted_after_it(self) -> None:
        harness = self.harness(sheets_of(2, lines=5))
        output = harness.call({"task": "drawing.note_value", "drawing_ids": ["84200"]})
        assist = output["data"]["assist"]
        self.assertEqual((assist["status"], assist["reason"], assist["model_calls"]), ("partial", PROJECT_BUDGET, 3))
        self.assertEqual((len(harness.provider.calls), len(output["data"]["proposals"])), (3, 3))
        [ended] = [line for line in harness.journal() if line["state"] == "partial"]
        self.assertEqual(
            (ended["reason"], ended["detail"]["project_calls"], ended["detail"]["project_limit"]), (PROJECT_BUDGET, 3, 3),
        )
        self.assertEqual([charge["charged"] for charge in self.charges(harness)], [1, 2, 3])

        for restarted in (False, True):
            if restarted:
                harness.restart()
            other = harness.call({"task": "drawing.note_value", "drawing_ids": ["84201"]})
            self.assertEqual(
                (other["data"]["assist"]["status"], other["data"]["assist"]["reason"]), ("budget_exhausted", PROJECT_BUDGET),
            )
            self.assertNotIn("poll_after_s", other["data"]["assist"])
            self.assertIn("项目预算", other["data"]["recovery_hint"])
        self.assertEqual(len(harness.provider.calls), 3)
        self.assertEqual(sum(1 for line in harness.journal() if line["state"] == "queued"), 1)

    def test_drawings_after_the_budget_is_spent_are_left_without_a_continue_hint(self) -> None:
        harness = self.harness(sheets_of(3, lines=3))
        harness.call({"task": "drawing.note_value", "drawing_ids": ["84200"]})
        output = harness.call({"task": "drawing.note_value"})
        self.assertEqual((output["data"]["pending"]["reason"], output["data"]["pending"]["count"]), (PROJECT_BUDGET, 1))
        self.assertTrue(harness.services.session_waits("desktop:s1").admit_request())  # the session could still wait
        self.assertNotIn("poll_after_s", output["data"]["assist"])
        self.assertEqual(output.get("next_hints") or [], [])
        self.assertTrue(any(
            warning.startswith("还有 1 张图本次未处理：本项目这一版图纸的后台模型判读已用满项目预算")
            for warning in output["warnings"]
        ))
        self.assertEqual(len(harness.provider.calls), 3)

    def test_jobs_running_at_once_share_the_budget(self) -> None:
        harness = self.harness(sheets_of(3, lines=3))
        harness.call({"task": "drawing.note_value"})
        background = harness.services.background
        self.assertEqual((len(harness.provider.calls), harness.services.jobs.charged(background.ledger())), (3, 3))

    def test_the_charge_not_the_admission_check_holds_the_limit(self) -> None:
        jobs = self.harness(sheets_of(1)).services.jobs
        seen: dict[str, Any] = {}

        def work(control) -> JobResult:
            first, second = _ProjectCharges(control, "drawings:v"), _ProjectCharges(control, "drawings:v")
            for _ in range(2):
                first.reserve(1.0)
            admitted = (first.admit_request(), second.admit_request())  # both see one request left
            seen.update(admitted=admitted, granted=(first.reserve(1.0), second.reserve(1.0)), refused=second.refused)
            return JobResult(COMPLETED)

        view, _ = jobs.submit("k", work, task_id="t.a")
        jobs.wait([view.job_id], 5.0)
        self.assertEqual(seen, {"admitted": (True, True), "granted": (1.0, None), "refused": True})
        self.assertEqual(jobs.charged("drawings:v"), 3)

    def test_a_new_import_of_the_drawings_starts_a_new_budget(self) -> None:
        sheets = sheets_of(2, lines=3)
        harness = self.harness(sheets)
        with mock.patch("cdm_ir.capabilities.assist_background.SWITCH_CHECK_S", 0.0):
            harness.call({"task": "drawing.note_value", "drawing_ids": ["84200"]})
            self.assertEqual(harness.services.background.project_calls_left(), 0)
            sheets.sheets["84201"] = [("1B1", "说明1：抗渗等级P10")]
            self.assertEqual(harness.services.background.project_calls_left(), 3)
            output = harness.call({"task": "drawing.note_value", "drawing_ids": ["84201"]})
        self.assertEqual(output["data"]["assist"]["status"], "completed")
        self.assertEqual(len(harness.provider.calls), 4)
        self.assertEqual(len({charge["ledger"] for charge in self.charges(harness)}), 2)

    def test_prewarm_stops_once_the_budget_is_spent(self) -> None:
        harness = self.harness(sheets_of(3, lines=3))
        harness.call({"task": "drawing.note_value", "drawing_ids": ["84200"]})
        with self.assertLogs("cdm_ir.capabilities.assist_background", level="INFO") as logs:
            self.assertEqual(harness.services.background.prewarm_now(), [])
        self.assertIn("project budget", "\n".join(logs.output))
        self.assertEqual(len(harness.provider.calls), 3)


class ProcessTests(unittest.TestCase):
    ELSEWHERE_JOB = {"state": "running", "reason": RUNNING_ELSEWHERE}

    def elsewhere(self, harness: Harness) -> Any:
        """The 84200 unit's key lock, held as another process would hold it (an flock belongs
        to its open file, so a second open file of this process stands in for that process)."""

        unit = harness.services.background.unit(harness.registry.find("drawing.note_value"), "drawing", drawing_id="84200")
        lock = harness.jobs_path.parent / LOCKS_DIR / (hashlib.sha256(unit.key.encode("utf-8")).hexdigest()[:32] + ".lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        handle = lock.open("a")
        self.addCleanup(handle.close)
        jobs_module.fcntl.flock(handle.fileno(), jobs_module.fcntl.LOCK_EX)
        return handle

    @unittest.skipIf(jobs_module.fcntl is None, "no fcntl on this platform")
    def test_a_unit_another_process_is_asking_reads_as_running_and_sends_nothing(self) -> None:
        harness = Harness(self, sheets=sheets_of(1), wait_cap_s=5.0)
        with self.elsewhere(harness):
            output = harness.call({"task": "drawing.note_value"})
        assist = output["data"]["assist"]
        self.assertEqual((assist["status"], assist["poll_after_s"], assist["job"]), ("running", 60, self.ELSEWHERE_JOB))
        self.assertEqual(
            [(row["status"], row.get("reason"), row["job"]) for row in output["data"]["runs"]],
            [("running", RUNNING_ELSEWHERE, self.ELSEWHERE_JOB)],
        )
        self.assertIn("另一进程在判读", output["data"]["recovery_hint"])
        self.assertEqual(harness.provider.calls, [])
        self.assertEqual(harness.call({"task": "drawing.note_value"})["data"]["assist"]["status"], "completed")
        self.assertEqual(len(harness.provider.calls), 1)

    @unittest.skipIf(jobs_module.fcntl is None, "no fcntl on this platform")
    def test_polling_it_submits_nothing_and_costs_the_session_no_call(self) -> None:
        harness = Harness(self, sheets=sheets_of(1), wait_cap_s=0.05)
        with self.elsewhere(harness):
            outputs = [harness.call({"task": "drawing.note_value"}) for _ in range(15)]
        for output in outputs:
            assist = output["data"]["assist"]
            self.assertEqual((assist["status"], assist["poll_after_s"], assist["job"]), ("running", 60, self.ELSEWHERE_JOB))
        self.assertEqual([line["state"] for line in harness.journal()], ["queued", "running", "interrupted"])
        self.assertEqual(harness.services.session_waits("desktop:s1").snapshot()["tool_calls"], 1)
        self.assertEqual(harness.provider.calls, [])
        harness.services.wait_cap_s = 5.0
        self.assertEqual(harness.call({"task": "drawing.note_value"})["data"]["assist"]["status"], "completed")
        self.assertEqual(len(harness.provider.calls), 1)

    @unittest.skipIf(jobs_module.fcntl is None, "no fcntl on this platform")
    def test_polling_it_ends_once_the_session_may_wait_no_more(self) -> None:
        with mock.patch("cdm_ir.capabilities.assist_support.SESSION_MAX_WAIT_S", 0.3):
            harness = Harness(self, sheets=sheets_of(1), wait_cap_s=0.1)
            with self.elsewhere(harness):
                outputs = [harness.call({"task": "drawing.note_value"}) for _ in range(6)]
        polls = [output["data"]["assist"].get("poll_after_s") for output in outputs]
        offered = [poll for poll in polls if poll is not None]
        self.assertIn(len(offered), (3, 4))  # every call after the first waits 0.1 s of the 0.3 for the lock
        self.assertEqual(polls, [60] * len(offered) + [None] * (len(polls) - len(offered)))
        self.assertEqual(outputs[-1].get("next_hints") or [], [])
        self.assertIn("不要再调本工具", outputs[-1]["data"]["recovery_hint"])
        self.assertEqual(harness.provider.calls, [])

    @unittest.skipIf(jobs_module.fcntl is None, "no fcntl on this platform")
    def test_once_the_other_process_lets_go_its_proposals_are_read_back(self) -> None:
        harness = Harness(self, sheets=sheets_of(1), wait_cap_s=5.0)
        background = harness.services.background
        unit = background.unit(harness.registry.find("drawing.note_value"), "drawing", drawing_id="84200")
        lock = self.elsewhere(harness)
        self.assertEqual(harness.call({"task": "drawing.note_value"})["data"]["assist"]["status"], "running")
        # that process's run stores its proposals in the project's workspace file, then lets go
        background.run_unit(unit, AssistBudget.for_job("max", planned=1), context=AssistCallContext(PROJECT))
        threading.Timer(0.3, lock.close).start()
        began = time.monotonic()
        output = harness.call({"task": "drawing.note_value"})
        self.assertLess(time.monotonic() - began, 2.0)  # the wait ended with the lock, not the 5 s cap
        self.assertEqual(
            (output["data"]["assist"]["status"], output["data"]["runs"][0]["reason"]), ("completed", "answered_before"),
        )
        self.assertEqual(len(output["data"]["proposals"]), 1)
        self.assertEqual(len(harness.provider.calls), 1)
        self.assertEqual(harness.services.session_waits("desktop:s1").snapshot()["tool_calls"], 1)

    def test_services_closed_while_a_reader_waits_for_their_lock_open_no_table(self) -> None:
        harness = Harness(self, sheets=sheets_of(1))
        services = harness.services
        reader: dict[str, Any] = {}
        blocked = threading.Event()

        class Spy:
            def __init__(self, lock) -> None:
                self.lock = lock

            def __enter__(self):
                if threading.current_thread() is reader.get("thread"):
                    blocked.set()
                return self.lock.__enter__()

            def __exit__(self, *exc):
                return self.lock.__exit__(*exc)

        services._lock = Spy(services._lock)
        with services._lock:
            reader["thread"] = threading.Thread(target=lambda: reader.update(jobs=services.jobs))
            reader["thread"].start()
            self.assertTrue(blocked.wait(5.0))
            services.close()
        reader["thread"].join(5.0)
        self.assertIsNone(reader["jobs"])
        self.assertFalse(harness.jobs_path.exists())


class PrewarmTests(unittest.TestCase):
    def test_prewarm_submits_every_enabled_scoped_unit_once(self) -> None:
        harness = Harness(self, sheets=sheets_of(3))
        submitted = harness.services.background.prewarm_now()
        self.assertEqual(
            sorted((view.task_id, view.scope.get("drawing_id") or "") for view in submitted),
            [("drawing.note_value", "84200"), ("drawing.note_value", "84201"), ("drawing.note_value", "84202"),
             ("structure.test_clause", "")],
        )
        self.assertEqual({view.origin for view in submitted}, {ORIGIN_PREWARM})
        harness.services.jobs.wait([view.job_id for view in submitted], 5.0)
        self.assertEqual(harness.services.background.prewarm_now(), [])
        output = harness.call({"task": "drawing.note_value"})
        self.assertEqual(output["data"]["assist"]["model_calls"], 0)
        self.assertEqual(len(output["data"]["proposals"]), 3)
        self.assertEqual(len(harness.provider.calls), 4)
        audit = [json.loads(line) for line in (harness.root / "assist" / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual({line["capability_id"] for line in audit}, {ORIGIN_PREWARM})
        self.assertEqual({line["session_ref"] for line in audit}, {"assist:background"})

    def test_prewarm_does_nothing_while_assist_is_off_and_skips_disabled_tasks(self) -> None:
        for settings, environ in ((ON, {}), (None, None), ({"assist": {"enabled": False}}, None)):
            with self.subTest(settings=settings, environ=environ):
                harness = Harness(self, sheets=sheets_of(2), settings=settings, environ=environ)
                self.assertIsNone(harness.services.prewarm())
                self.assertEqual(harness.services.background.prewarm_now(), [])
                self.assertFalse(harness.jobs_path.exists())
                self.assertEqual(harness.provider.calls, [])
        harness = Harness(self, sheets=sheets_of(2), settings={"assist": {"enabled": True, "tasks": {"drawing.note_value": False}}})
        self.assertEqual([view.task_id for view in harness.services.background.prewarm_now()], ["structure.test_clause"])
        harness = Harness(self, sheets=sheets_of(2), background=False)
        self.assertIsNone(harness.services.prewarm())

    def test_prewarm_failures_never_reach_the_caller(self) -> None:
        def broken(build):
            raise RuntimeError("sheet unreadable")

        registry = task_registry()
        registry.register(sheet_task(), scope="drawing", builder=broken, replace=True)
        harness = Harness(self, sheets=sheets_of(2), registry=registry)
        with self.assertLogs("cdm_ir.capabilities.assist_background", level="WARNING"):
            submitted = harness.services.background.prewarm_now()
        self.assertEqual([view.task_id for view in submitted], ["structure.test_clause"])

        with mock.patch.object(type(harness.services.background), "prewarm_now", side_effect=RuntimeError("down")):
            with self.assertLogs("cdm_ir.capabilities.assist_background", level="WARNING"):
                thread = harness.services.prewarm()
                thread.join(5.0)
        with mock.patch.object(type(harness.services), "background", new_callable=mock.PropertyMock, side_effect=RuntimeError("x")):
            self.assertIsNone(harness.services.prewarm())
        with mock.patch.object(type(harness.services), "config", side_effect=RuntimeError("settings unreadable")):
            with self.assertLogs("cdm_ir.capabilities.assist_background", level="WARNING"):
                self.assertIsNone(harness.services.background.prewarm())

    def test_a_prewarm_asked_for_while_one_runs_goes_round_again(self) -> None:
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        task = sheet_task()
        build = sheet_builder(task)
        seen: list[str] = []

        def slow(request):
            seen.append(request.drawing_id)
            if len(seen) == 1:
                entered.set()
                release.wait(5.0)
            return build(request)

        registry = AssistRegistry()
        registry.register(task, scope="drawing", builder=slow)
        harness = Harness(self, sheets=sheets_of(1), registry=registry)
        first = threading.Thread(target=harness.services.background.prewarm_now)
        first.start()
        self.assertTrue(entered.wait(5.0))
        harness.sheets.sheets["84299"] = [("1B9", "说明1：抗渗等级P8")]  # a sheet that came in meanwhile
        self.assertEqual(harness.services.background.prewarm_now(), [])  # the running one goes round again
        release.set()
        first.join(5.0)
        self.assertFalse(first.is_alive())
        queued = [line["scope"].get("drawing_id") for line in harness.journal() if line["state"] == "queued"]
        self.assertEqual(sorted(queued), ["84200", "84299"])
        self.assertEqual(seen.count("84200"), 1)


def prewarm_on(case: unittest.TestCase) -> None:
    """Turns runtime prewarming on for this process until ``case`` ends (the bridge's switch)."""

    from cdm_ir.vnext.runtime import enable_assist_prewarm

    enable_assist_prewarm()
    case.addCleanup(enable_assist_prewarm, False)


class RuntimePrewarmTests(unittest.TestCase):
    def runtime(self, *, prewarm: bool = True):
        from cdm_ir.vnext.runtime import ProjectRuntime

        if prewarm:
            prewarm_on(self)
        tmp = tempfile.TemporaryDirectory(prefix="assist-runtime-")
        self.addCleanup(tmp.cleanup)
        runtime = ProjectRuntime.initialize(Path(tmp.name) / "project", "project:prewarm")
        self.addCleanup(runtime.close)
        outputs = Path(tmp.name) / "compiled"
        outputs.mkdir()
        return runtime, outputs

    def test_prewarm_is_off_unless_this_process_turned_it_on(self) -> None:
        from cdm_ir.vnext.runtime import assist_prewarm_enabled, enable_assist_prewarm

        runtime, outputs = self.runtime(prewarm=False)
        self.assertFalse(assist_prewarm_enabled())
        with mock.patch.object(runtime, "assist_services", side_effect=AssertionError("prewarm while off")):
            runtime.set_compiler_outputs_ref(outputs, auto_import=False)  # a CLI command or the import worker
            self.assertIsNone(runtime.prewarm_assist())
        self.assertFalse(runtime.layout.assist_jobs.exists())
        enable_assist_prewarm()
        self.addCleanup(enable_assist_prewarm, False)
        with mock.patch.object(runtime, "assist_services") as services:
            runtime.prewarm_assist()
            self.assertEqual(services.return_value.prewarm.call_count, 1)
            with mock.patch("cdm_ir.vnext.runtime.os.getpid", return_value=os.getpid() + 1):  # a fork of it
                self.assertIsNone(runtime.prewarm_assist())
            enable_assist_prewarm(False)
            self.assertIsNone(runtime.prewarm_assist())
            self.assertEqual(services.return_value.prewarm.call_count, 1)

    def test_compiler_outputs_and_a_completed_intake_prewarm(self) -> None:
        from cdm_ir.harness.contracts import StopReason
        from cdm_ir.vnext.runtime import ProjectRuntime

        runtime, outputs = self.runtime()
        with mock.patch.object(ProjectRuntime, "prewarm_assist") as prewarm:
            runtime.set_compiler_outputs_ref(outputs, auto_import=False)
            self.assertEqual(prewarm.call_count, 1)
            runtime.set_compiler_outputs_ref(None)
            self.assertEqual(prewarm.call_count, 1)

            class FakeRunner:
                stop = StopReason.COMPLETED

                def __init__(self, **_kwargs) -> None:
                    pass

                def run(self, header, playbook_id, *, search_text=None):
                    return mock.Mock(stop_reason=FakeRunner.stop, session_id="session:intake")

            quiet = {name: mock.DEFAULT for name in ("rebuild_digest", "_write_intake_audit", "_patch_manifest", "_compiler_catalog_hash")}
            with mock.patch("cdm_ir.deterministic.DeterministicRunner", FakeRunner), \
                    mock.patch.object(runtime, "capability_registry", return_value=CapabilityRegistry()), \
                    mock.patch.multiple(runtime, **quiet):
                runtime._run_playbook(None, "intake_pipeline")
                self.assertEqual(prewarm.call_count, 2)
                FakeRunner.stop = next(reason for reason in StopReason if reason is not StopReason.COMPLETED)
                runtime._run_playbook(None, "intake_pipeline")
                runtime._run_playbook(None, "plan_intake")
                self.assertEqual(prewarm.call_count, 2)

    def test_prewarm_failures_never_fail_startup(self) -> None:
        runtime, outputs = self.runtime()
        with mock.patch.object(runtime, "assist_services", side_effect=RuntimeError("no assist")):
            with self.assertLogs("cdm_ir.vnext.runtime", level="WARNING"):
                self.assertIsNone(runtime.prewarm_assist())
                runtime.set_compiler_outputs_ref(outputs, auto_import=False)
        self.assertEqual(runtime.layout.read_manifest()["compiler_outputs_ref"], str(outputs.resolve()))

    def test_assist_off_starts_nothing(self) -> None:
        runtime, outputs = self.runtime()
        with mock.patch.dict("os.environ", {"CDM_IR_ASSIST": ""}):
            runtime.set_compiler_outputs_ref(outputs, auto_import=False)
            self.assertIsNone(runtime.prewarm_assist())
        self.assertFalse(runtime.layout.assist_jobs.exists())
        self.assertIsNone(runtime.assist_services()._jobs)


if __name__ == "__main__":
    unittest.main()
