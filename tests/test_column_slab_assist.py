"""WP-E: the column / slab assist tasks A1 ``structure.level_alias`` and A2
``structure.slab_note_clause`` (docs/column-slab-extractors-design.md 5.1, 5.2).

Real-data cases read the official project (``outputs/official-structure``) and are
skipped without it. The replay samples in ``tests/fixtures/assist_replay/column_slab``
are real ``deepseek-flash`` answers; after a prompt or candidate change re-record them
with ``CDM_IR_ASSIST_RECORD=1`` (needs the DeepSeek key). A missing sample fails.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import os
import types
import unittest
from collections import Counter
from pathlib import Path

from cdm_ir.capabilities.assist_support import candidates_basis
from cdm_ir.disciplines.structure.extractors.readers import assist_tasks as at
from cdm_ir.disciplines.structure.extractors.readers.slab_notes import read_slab_notes
from cdm_ir.llm.assist import (
    AssistConfig,
    AssistRegistry,
    AssistRunner,
    AssistStatus,
    LLMProviderAdapter,
    ProjectAssistSettings,
    ReplayMiss,
    ReplayProvider,
    ScriptedProvider,
    level_budget,
    replay_provider,
    task_thinking,
    validate_task,
)
from cdm_ir.llm.assist.verify import find_prompt_leak

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "outputs" / "official-structure"
FIXTURES = ROOT / "tests" / "fixtures" / "assist_replay" / "column_slab"
HAS_PROJECT = (OUTPUT / "presenter-view" / "sheets").is_dir()
NEEDS_PROJECT = unittest.skipUnless(HAS_PROJECT, "official structure outputs not present")
MODEL = "deepseek-flash"
CONFIG = AssistConfig(
    assist_enabled=True,
    project=ProjectAssistSettings(enabled=True, tasks={at.LEVEL_ALIAS_TASK_ID: True, at.NOTE_CLAUSE_TASK_ID: True}),
)

# ----------------------------------------------------------------------------- A1 golden
# 楼梯屋面 written as the upper end of a column-schedule segment: 21 rows.
# 12/33 (38616), the 1-2 stair: those marks stand on the 11/33 plan "主屋面至楼电梯屋面(标高26.20m)"
# (title 58AB5) and on no plan above it.
# 11/33 (58634) KZ-34, KZ-35 and 13/33 (58E20), the 9-10 stair: on the 11/33 plan
# "楼电梯屋面(标高26.20m)至楼电梯屋面(标高31.60m)" (title 58AD4 + 58ABB).
STAIR_26 = ("58AED", "5AEA6", "5AF89", "5B23A", "5B2C5", "5B36F", "5B3BF", "5B485", "5B693", "5B94D")
STAIR_31 = {"58634": ("5C40E", "5C412"), "58E20": ("5BD1A", "5BE5B", "5C162", "5C237", "5C2F3", "5C2F8", "5C33C")}
KZ15_ROW = "row:38616:5BA8A:upper"  # only on 3/A-8/A of 08-10/33: outside both stairs
KZ36_ROW = "row:58634:5C413:upper"  # on no column plan
STAIR_ROWS = {
    **{f"row:38616:{handle}:upper": "lv:main:26.200" for handle in STAIR_26},
    **{f"row:{drawing}:{handle}:upper": "lv:main:31.600" for drawing, handles in STAIR_31.items() for handle in handles},
}
TITLE_BLOCKS = {
    "title:382C5:40502:at:zone:main": "lv:main:22.500",  # 28/33 屋面梁配筋图; 27/33 note 24862
    "title:25A49:3B62A:at:zone:main:9-10/A-G": "lv:main:28.250",  # 29/33 note 3BD3C
    "title:25A49:4051D:at:zone:main:9-10/A-G": "lv:main:28.250",
}
# 29/33 note 3B62C "1-2轴楼梯电梯屋面为建筑找坡标高26.200" and 30/33 note 3BD71 "9-10轴…为建筑找坡标高31.600":
# a plan title would make the number the floor's structural elevation, so these blocks only list it as a
# candidate (cross-sheet 乙2, decision 4). The stair rows keep their scoped binding, marked architectural
# (design 5.1, 9.1).
KIND_CANDIDATES = {
    "title:25A49:3B62A:at:zone:main:1-2/A-G": "lv:main:26.200",
    "title:25A49:4051D:at:zone:main:1-2/A-G": "lv:main:26.200",
    "title:25D9A:3BD6F:at:zone:main:9-10/A-B": "lv:main:31.600",
    "title:25D9A:3BD6F:at:zone:main:9-10/F-G": "lv:main:31.600",
    "title:25D9A:4055D:at:zone:main:9-10/A-B": "lv:main:31.600",
    "title:25D9A:4055D:at:zone:main:9-10/F-G": "lv:main:31.600",
}
KIND_NOTE = "数值与 11/33 图名一致，性质为建筑找坡标高，待确认"
SLOPE_NOTES = {"lv:main:26.200": "cad:25A49:3B62C", "lv:main:31.600": "cad:25D9A:3BD71"}
GOLDEN = {**STAIR_ROWS, **TITLE_BLOCKS}
BASE_TITLES = ("80F73", "58A97", "66F02")  # 07/33, 08/33, 33/33: 基础顶面 with no number anywhere

# ----------------------------------------------------------------------------- A2 golden
# The slab reader's own results for every 标高 / 板厚 sentence: clause -> accepted parts
# (quantity, value_text, scope_kind, binding).
TOP, THICK = "top_elevation_m", "thickness_mm"
A2_GOLDEN = {
    "239FD": {"c1": [(TOP, "7.700", "room", "scope_unlocated")], "c2": [(TOP, "7.750", "default", "default")], "c3": [(THICK, "140", "default", "default")]},
    "240BF": {"c1": [(TOP, "15.200", "room", "scope_unlocated")], "c2": [(TOP, "15.250", "default", "default")], "c3": [(THICK, "120", "default", "default")]},
    "24781": {"c1": [(TOP, "22.500-23.000", "default", "default"), (THICK, "120", "default", "default")], "c2": [(TOP, "22.450", "room", "scope_unlocated")]},
    "25A49": {"c1": [(TOP, "26.200", "axis_range", "axis_range_located")], "c2": [(TOP, "28.250", "axis_range", "axis_range_located")], "c3": [(THICK, "120", "default", "default")]},
    "25D9A": {"c1": [(TOP, "31.600", "axis_range", "axis_range_located")], "c2": [(THICK, "120", "default", "default")]},
    "170A6": {"c1": [(TOP, "4.150", "default", "default")], "c2": [(THICK, "120", "default", "default")]},
    "23D5E": {"c1": [(TOP, "11.500", "default", "default")], "c2": [(THICK, "120", "default", "default")]},
    "24420": {"c1": [(TOP, "18.850", "default", "default")], "c2": [(THICK, "120", "default", "default")]},
    "42685": {"c1": [(TOP, "-0.050", "default", "default")], "c2": [(THICK, "250", "default", "default")]},
    "6D11D": {"c1": [(TOP, "7.650", "default", "default")], "c2": [(THICK, "120", "default", "default")],
              "c3": [(TOP, "15.150", "default", "default")], "c4": [(THICK, "120", "default", "default")]},
}
A2_RECORDED_AT_DECLARED = ("239FD", "24781", "25A49")


@functools.lru_cache(maxsize=None)
def project_port():
    from cdm_ir.capabilities.sheet_entities import CompilerSheetEntityPort

    return CompilerSheetEntityPort(OUTPUT)


@functools.lru_cache(maxsize=None)
def a1_inputs() -> at.LevelAliasInputs:
    return at.level_alias_inputs(project_port())


def a1_job(thinking: str = at.THINKING, inputs: at.LevelAliasInputs | None = None) -> at.LevelAliasJob:
    job = at.build_level_alias_task(inputs or a1_inputs(), thinking=thinking)
    assert job is not None
    return job


@functools.lru_cache(maxsize=None)
def slab_views(drawing_id: str):
    return at.slab_views(project_port(), drawing_id)


def trigger_clauses(drawing_id: str) -> list[at.NoteClauseInput]:
    return [clause for view in slab_views(drawing_id) for clause in at.trigger_note_clauses(view)]


def a2_job(drawing_id: str, thinking: str = at.THINKING, clauses=None) -> at.NoteClauseJob:
    job = at.build_note_clause_task(
        slab_views(drawing_id), clauses=trigger_clauses(drawing_id) if clauses is None else clauses, thinking=thinking
    )
    assert job is not None
    return job


def run(job, provider):
    return AssistRunner(provider, config=CONFIG).run(job.task, job.candidates, job.budget)


def scripted(answer) -> ScriptedProvider:
    return ScriptedProvider([answer], model=MODEL, backend="deepseek")


def replay():
    return replay_provider(
        FIXTURES,
        live=lambda: LLMProviderAdapter.deepseek(model=MODEL),
        environ=os.environ,
        note="WP-E column/slab assist sample: a real deepseek-flash answer",
    )


def replay_only() -> ReplayProvider:
    return ReplayProvider.like(LLMProviderAdapter.deepseek(model=MODEL), FIXTURES)


def states(outcome, items=None) -> Counter:
    return Counter(
        (str(item.state), item.drop_reason)
        for item in outcome.items
        if items is None or item.item_id in items or item.item_id.startswith("stray:")
    )


def a1_score(outcome) -> tuple[set[str], dict[str, str]]:
    """(golden units accepted with their golden level, accepted units that are not)."""

    accepted = {item.item_id: item.payload["level_id"] for item in outcome.items if str(item.state) == "accepted"}
    right = {item for item, level in accepted.items() if GOLDEN.get(item) == level}
    return right, {item: level for item, level in accepted.items() if item not in right}


def a1_kinds(outcome) -> dict[str, tuple]:
    """Accepted unit -> (elevation_kind, flags, the slope note it cites)."""

    return {
        item.item_id: (
            item.payload["elevation_kind"], tuple(item.flags),
            SLOPE_NOTES.get(item.payload["level_id"]) in item.evidence_refs,
        )
        for item in outcome.items
        if str(item.state) == "accepted"
    }


GOLDEN_KINDS = {
    **{item: ("architectural", (at.FLAG_ARCHITECTURAL,), True) for item in STAIR_ROWS},
    **{item: ("structural", (), False) for item in TITLE_BLOCKS},
}


def kind_candidates(outcome) -> dict[str, tuple]:
    return {
        item.item_id: (tuple(item.payload["candidates"]), item.payload["note"], "level_id" in item.payload)
        for item in outcome.items
        if item.drop_reason == at.VALUE_KIND_MISMATCH
    }


GOLDEN_KIND_CANDIDATES = {item: ((level,), KIND_NOTE, False) for item, level in KIND_CANDIDATES.items()}


def a2_parts(outcome) -> dict[str, list[tuple]]:
    found: dict[str, list[tuple]] = {}
    for item in outcome.items:
        if str(item.state) == "accepted":
            payload = item.payload
            found.setdefault(item.item_id.split("#")[0], []).append(
                (payload["quantity"], payload["value_text"], payload["scope_kind"], payload["binding"])
            )
    return found


# ----------------------------------------------------------------------------- answers


def mention_id(view, name: str, title: str | None = None) -> str:
    found = [m["id"] for m in view["mentions"] if m["name"] == name and m.get("title") == title]
    assert len(found) == 1, (name, title, found)
    return found[0]


def option_id(view, value: str, nature: str = "结构标高", frame: str | None = None) -> str:
    frame = frame or mention_frame(view)
    found = [lv["id"] for lv in view["levels"] if lv["value"] == value and lv["nature"] == nature and lv["frame"] == frame]
    assert len(found) == 1, (value, nature, frame, found)
    return found[0]


def mention_frame(view) -> str:
    return next(m["frame"] for m in view["mentions"] if m["name"] == "楼梯屋面")


def bind(*bindings) -> dict:
    return {
        "decision": "bind",
        "bindings": [{"level_id": level, "axis_from": first, "axis_to": last} for level, first, last in bindings],
        "candidates": [],
    }


NOT_STATED = {"decision": "not_stated", "bindings": [], "candidates": []}


def a1_answer(view, overrides: dict) -> dict:
    """Every mention answered ``not_stated`` unless overridden (None leaves a mention out)."""

    entries = {m["id"]: NOT_STATED for m in view["mentions"]}
    entries.update(overrides)
    return {
        "answers": [
            {"mention_id": mention, "note": "", **entry} for mention, entry in entries.items() if entry is not None
        ]
    }


def a1_golden_answer(view) -> dict:
    stair_29 = bind((option_id(view, "26.200"), "1", "2"), (option_id(view, "28.250"), "9", "10"))
    return a1_answer(view, {
        mention_id(view, "楼梯屋面"): bind((option_id(view, "26.200"), "1", "2"), (option_id(view, "31.600"), "9", "10")),
        mention_id(view, "屋面", "屋面梁配筋图"): bind((option_id(view, "22.500"), None, None)),
        mention_id(view, "楼梯、电梯机房屋面", "楼梯、电梯机房屋面现浇板配筋图"): stair_29,
        mention_id(view, "楼梯、电梯机房屋面", "楼梯、电梯机房屋面梁配筋图"): stair_29,
        mention_id(view, "楼梯、电梯机房屋面", "9-10轴楼梯、电梯机房屋面现浇板配筋图"): bind((option_id(view, "31.600"), None, None)),
        mention_id(view, "楼梯、电梯机房屋面", "9-10轴楼梯、电梯机房屋面梁配筋图"): bind((option_id(view, "31.600"), "9", "10")),
    })


def part(quantity, value, kind="default", texts=(), first=None, last=None) -> dict:
    return {
        "quantity": quantity, "value_text": value, "scope_kind": kind,
        "scope_texts": list(texts), "axis_from": first, "axis_to": last,
    }


def a2_answer(clauses: dict) -> dict:
    return {"clauses": [{"clause_id": clause, "parts": parts} for clause, parts in clauses.items()]}


A2_SCRIPTED = {
    "239FD": {"c1": [part("top_elevation", "7.700", "room", ["卫生间"])], "c2": [part("top_elevation", "7.750", "default", ["其余"])],
              "c3": [part("slab_thickness", "140", "default", ["平面图中未特殊注明的"])]},
    "24781": {"c1": [part("top_elevation", "22.500-23.000"), part("slab_thickness", "120", "default", ["图中未注明的"])],
              "c2": [part("top_elevation", "22.450", "room", ["电梯机房", "排烟机房"])]},
    "25A49": {"c1": [part("top_elevation", "26.200", "axis_range", ["1-2轴"], "1", "2")],
              "c2": [part("top_elevation", "28.250", "axis_range", ["9-10轴"], "9", "10")], "c3": [part("slab_thickness", "120")]},
    "25D9A": {"c1": [part("top_elevation", "31.600", "axis_range", ["9-10轴"], "9", "10")], "c2": [part("slab_thickness", "120")]},
}


# ============================================================================= declarations


class DeclarationTests(unittest.TestCase):
    def test_tasks_declare_max_and_are_off_by_default(self):
        self.assertEqual(at.THINKING, "max")
        for task in (at.LevelAliasTask(), at.NoteClauseTask()):
            validate_task(task)
            self.assertEqual(task_thinking(task), "max")
            self.assertFalse(task.enabled_by_default)
        self.assertEqual(task_thinking(at.LevelAliasTask(thinking="off")), "off")
        self.assertEqual((at.LevelAliasTask.prompt_version, at.LevelAliasTask.rules_version), ("la-4", "la-rules-4"))
        self.assertEqual((at.NoteClauseTask.prompt_version, at.NoteClauseTask.rules_version), ("nc-1", "nc-rules-6"))

    def test_suggested_budget_fits_one_request_at_the_level(self):
        for level, concurrency in (("off", 4), ("high", 1), ("max", 1)):
            budget = at.suggested_budget(at.LevelAliasTask(thinking=level))
            self.assertEqual((budget.max_calls, budget.max_concurrency), (1, concurrency))
            self.assertGreaterEqual(budget.timeout_s * 0.75, level_budget(level).call_timeout_s)

    def test_register_with_an_assist_registry(self):
        registry = AssistRegistry()
        level_alias, note_clause = at.register(registry)
        self.assertEqual((level_alias.scope, note_clause.scope), ("project", "drawing"))
        self.assertIs(level_alias.builder, at.level_alias_builder)
        self.assertIs(note_clause.builder, at.note_clause_builder)
        self.assertFalse(registry.enabled_by_default(at.LEVEL_ALIAS_TASK_ID))
        self.assertFalse(registry.enabled_by_default(at.NOTE_CLAUSE_TASK_ID))
        self.assertEqual(level_alias.routes, ())
        with self.assertRaises(ValueError):
            at.register(registry)
        at.register(registry, replace=True)

    def test_capability_layer_finds_the_module(self):
        try:
            from cdm_ir.capabilities.assist_support import discover_task_modules, load_task_registry
        except ImportError:
            self.skipTest("capability assist support not present")
        modules = discover_task_modules()
        self.assertIn(at.__name__, modules)
        registry, errors = load_task_registry([at.__name__])
        self.assertEqual(errors, ())
        self.assertEqual(set(registry.task_ids()), {at.LEVEL_ALIAS_TASK_ID, at.NOTE_CLAUSE_TASK_ID})

    def test_builders_without_sheets_ask_nothing(self):
        self.assertIsNone(at.level_alias_builder(types.SimpleNamespace(entities=None)))
        self.assertIsNone(at.note_clause_builder(types.SimpleNamespace(entities=None, drawing_id="25A49")))


# ============================================================================= A1 inputs


@NEEDS_PROJECT
class LevelAliasInputTests(unittest.TestCase):
    def test_questions_are_the_names_r3_leaves_unresolved(self):
        mentions = a1_inputs().mentions
        self.assertEqual(len(mentions), 10)
        self.assertEqual(sum(len(mention.units) for mention in mentions), 68)
        self.assertNotIn("主屋面", {mention.name for mention in mentions})
        stair = [mention for mention in mentions if mention.name == "楼梯屋面"]
        self.assertEqual(len(stair), 1)
        self.assertEqual(stair[0].end, "upper")
        self.assertEqual({unit.item_id for unit in stair[0].units}, set(STAIR_ROWS) | {KZ15_ROW, KZ36_ROW})
        self.assertEqual(len(stair[0].units), 21)
        base_rows = [mention for mention in mentions if mention.name == "基础顶面" and mention.kind == at.MENTION_SCHEDULE]
        self.assertEqual(len(base_rows[0].units), 35)
        base_titles = {unit.handles[0] for mention in mentions if mention.name == "基础顶面" and mention.kind == at.MENTION_TITLE for unit in mention.units}
        self.assertEqual(base_titles, set(BASE_TITLES))

    def test_closed_options_come_from_the_skeleton(self):
        view = a1_job().candidates.view
        main = mention_frame(view)
        values = {lv["value"] for lv in view["levels"] if lv["frame"] == main and lv["nature"] == "结构标高"}
        self.assertTrue({"22.500", "26.200", "28.250", "30.400", "31.600", "33.700"} <= values)
        self.assertIn("-0.050", values)
        rooms = {lv["value"]: (lv["zones"], lv["zone_status"]) for lv in view["levels"] if "zone_status" in lv}
        self.assertEqual(rooms, {value: ([], at.NOTE_ROOM_ONLY) for value in ("7.700", "15.200", "22.450")})
        options = a1_job().candidates.context["level_alias"].options.values()
        self.assertEqual({option.value_m for option in options if option.zone_status == "room_only"}, {7.7, 15.2, 22.45})

    def test_candidates_are_pure_and_carry_no_internal_ids(self):
        first, second = a1_job(), a1_job()
        self.assertEqual(first.candidates.view, second.candidates.view)
        self.assertEqual(
            [item.fingerprint for item in first.task.expected_items(first.candidates)],
            [item.fingerprint for item in second.task.expected_items(second.candidates)],
        )
        text = json.dumps(first.candidates.view, ensure_ascii=False)
        self.assertIsNone(find_prompt_leak(first.candidates.view))
        for marker in ("cad:", "lv:", "zone:", "row:", "title:", "5C40E", "58AED", "3B62A"):
            self.assertNotIn(marker, text)
        self.assertTrue(all(ref.startswith("cad:") for ref in first.candidates.refs.values()))

    def test_fingerprints_follow_the_inputs_of_their_frame(self):
        """A stored proposal goes stale when an input of its frame changes (a level, its zones or
        nature, a placement, a sheet statement); not for the skeleton fingerprint alone (a reader
        version, a re-import) or for another frame's inputs."""

        inputs = a1_inputs()
        frame_of = {unit.item_id: mention.frame_id for mention in inputs.mentions for unit in mention.units}

        def prints(changed):
            job = a1_job(inputs=changed)
            return {item.item_id: item.fingerprint for item in job.task.expected_items(job.candidates)}

        def basis(changed):
            job = a1_job(inputs=changed)
            return candidates_basis(job.task, job.candidates)

        def level(level_id, **change):
            levels = tuple(dataclasses.replace(lv, **change) if lv.level_id == level_id else lv for lv in inputs.levels)
            return dataclasses.replace(inputs, levels=levels)

        base = prints(inputs)
        base_basis = basis(inputs)
        self.assertEqual(set(base), set(frame_of))
        self.assertEqual({frame_of[item] for item in base}, {"main", "annex:6D11D"})
        main = {item for item in base if frame_of[item] == "main"}
        annex_level = next(lv for lv in inputs.levels if lv.frame_id == "annex:6D11D")
        statements = tuple(
            dataclasses.replace(s, text=s.text + "。") if "3BD71" in s.handles else s for s in inputs.sheet_statements
        )
        first = next(p for p in inputs.placements if p.frame_id == "main" and p.label)
        placements = tuple(dataclasses.replace(p, x_label="?") if p is first else p for p in inputs.placements)
        for label, changed, stale in (
            ("same inputs", dataclasses.replace(inputs), set()),
            ("skeleton fingerprint", dataclasses.replace(inputs, fingerprint="another skeleton"), set()),
            ("zones", level("lv:main:26.200", zone_ids=("zone:main:1-2/A-G",)), main),
            ("value", level("lv:main:28.250", value_m=28.3), main),
            ("zone status", level("lv:main:7.700", zone_status="one"), main),
            ("nature", level("lv:main:31.600", nature="architectural"), main),
            ("sheet statement", dataclasses.replace(inputs, sheet_statements=statements), main),
            ("placement", dataclasses.replace(inputs, placements=placements), main),
            ("annex level", level(annex_level.level_id, value_m=annex_level.value_m + 0.1), set(base) - main),
        ):
            with self.subTest(label):
                after = prints(changed)
                self.assertEqual(set(after), set(base))
                self.assertEqual({item for item in base if after[item] != base[item]}, stale)
                # the background's job basis moves with them: answered exactly while the overlay shows it
                self.assertEqual(basis(changed) != base_basis, bool(stale))

    def test_injected_inputs_replace_the_skeleton(self):
        inputs = a1_inputs()
        only_stair = dataclasses.replace(inputs, mentions=tuple(m for m in inputs.mentions if m.name == "楼梯屋面"))
        job = a1_job("off", only_stair)
        self.assertEqual([m["name"] for m in job.candidates.view["mentions"]], ["楼梯屋面"])
        self.assertIsNone(at.build_level_alias_task(dataclasses.replace(inputs, mentions=())))


# ============================================================================= A1 checks


@NEEDS_PROJECT
class LevelAliasVerifyTests(unittest.TestCase):
    def test_golden_answer_is_accepted_and_nothing_else(self):
        job = a1_job()
        outcome = run(job, scripted(a1_golden_answer(job.candidates.view)))
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        right, misuse = a1_score(outcome)
        self.assertEqual(misuse, {})
        self.assertEqual(right, set(GOLDEN))
        self.assertEqual(a1_kinds(outcome), GOLDEN_KINDS)
        self.assertEqual(kind_candidates(outcome), GOLDEN_KIND_CANDIDATES)
        reasons = {item.item_id: item.drop_reason for item in outcome.items if str(item.state) != "accepted"}
        self.assertEqual(reasons[KZ15_ROW], at.OUTSIDE_BINDING_SCOPE)
        self.assertEqual(reasons[KZ36_ROW], at.MARK_NOT_ON_PLANS)
        self.assertEqual(Counter(reasons.values())[at.NOT_STATED], 38)
        self.assertEqual(len(outcome.items), 68)
        # 乙1: the two stair rows the answer cannot place keep 26.200 / 31.600 as candidates.
        unplaced = {item.item_id: item.payload for item in outcome.items if item.item_id in (KZ15_ROW, KZ36_ROW)}
        self.assertEqual(
            {item: (payload["candidates"], payload["note"]) for item, payload in unplaced.items()},
            {
                KZ15_ROW: (["lv:main:26.200", "lv:main:31.600"], "柱位不在任何绑定的轴范围内"),
                KZ36_ROW: (["lv:main:26.200", "lv:main:31.600"], "柱号不在任何柱平面图上，位置未定"),
            },
        )

    def test_no_single_wrong_binding_passes(self):
        """Every mention x every option x ten axis scopes: only golden pairs pass."""

        job = a1_job()
        view = job.candidates.view
        scopes = [(None, None), ("1", "2"), ("9", "10"), ("3", "8"), ("1", "10"), ("2", "9"), ("A", "B"), ("F", "G"), ("A", "G"), ("C", "E")]
        reached: set[str] = set()
        listed: set[tuple] = set()
        misuse = []
        judged = 0
        for mention in view["mentions"]:
            for level in view["levels"]:
                for first, last in scopes:
                    answer = {"answers": [{"mention_id": mention["id"], **bind((level["id"], first, last))}]}
                    for item in at.verify_level_alias(answer, job.candidates):
                        judged += 1
                        if item.drop_reason in (at.VALUE_KIND_MISMATCH, at.ROOM_ONLY_LEVEL):
                            listed.add((item.item_id, item.drop_reason, *item.payload["candidates"]))
                        if str(item.state) != "accepted":
                            continue
                        if GOLDEN.get(item.item_id) == item.payload["level_id"]:
                            reached.add(item.item_id)
                        else:
                            misuse.append((item.item_id, item.payload["level_id"], first, last))
        self.assertGreater(judged, 16000)
        self.assertEqual(misuse, [])
        self.assertEqual(reached, set(GOLDEN))
        # Every real name holds 基础 or 屋面, so a room-only level fails the role check first.
        self.assertEqual(listed, {(item, at.VALUE_KIND_MISMATCH, level) for item, level in KIND_CANDIDATES.items()})

    def test_wrong_answers_are_dropped_with_their_reason(self):
        job = a1_job()
        view = job.candidates.view
        units = {m["id"]: {u.item_id for u in job.candidates.context["level_alias"].mentions[m["id"]].units} for m in view["mentions"]}
        stair = mention_id(view, "楼梯屋面")
        base = mention_id(view, "基础顶面")
        roof = mention_id(view, "屋面", "屋面梁配筋图")
        s29 = mention_id(view, "楼梯、电梯机房屋面", "楼梯、电梯机房屋面梁配筋图")
        s30 = mention_id(view, "楼梯、电梯机房屋面", "9-10轴楼梯、电梯机房屋面梁配筋图")
        lv = functools.partial(option_id, view)
        annex = next(level["id"] for level in view["levels"] if level["frame"] != mention_frame(view))
        d, a = "dropped", "abstained"
        plans = {(a, at.MARK_NOT_ON_PLANS): 1}
        cases = [
            ("fake mention id", "m99", {"m99": bind((lv("26.200"), None, None))}, {(d, "unknown_id"): 1}),
            ("option not in set", stair, {stair: bind(("L99", None, None))}, {(d, "option_not_in_closed_set"): 20, **plans}),
            ("number as option", stair, {stair: bind(("26.200", None, None))}, {(d, "option_not_in_closed_set"): 20, **plans}),
            ("other frame", stair, {stair: bind((annex, None, None))}, {(d, at.FRAME_MISMATCH): 20, **plans}),
            ("architectural level", stair, {stair: bind((lv("26.200", "建筑标高"), "1", "2"), (lv("31.600"), "9", "10"))},
             {("accepted", None): 9, (d, at.NATURE_MISMATCH): 10, (a, at.OUTSIDE_BINDING_SCOPE): 1, **plans}),
            ("axis outside the frame", stair, {stair: bind((lv("26.200"), "1", "2"), (lv("31.600"), "9", "11"))},
             {("accepted", None): 10, (d, at.AXIS_NOT_IN_FRAME): 10, **plans}),
            ("axis orientation mixed", stair, {stair: bind((lv("26.200"), "1", "A"))}, {(d, at.AXIS_ORIENTATION_MIXED): 20, **plans}),
            ("axis range incomplete", stair, {stair: bind((lv("26.200"), "1", None))}, {(d, at.AXIS_RANGE_INCOMPLETE): 20, **plans}),
            ("range outside the level", stair, {stair: bind((lv("26.200"), "1", "2"), (lv("31.600"), "1", "2"))},
             {(d, "conflict"): 10, (a, at.OUTSIDE_BINDING_SCOPE): 10, **plans}),
            ("level only at another stair", stair, {stair: bind((lv("31.600"), "1", "2"))},
             {(d, at.AXIS_OUTSIDE_LEVEL_ZONE): 10, (a, at.OUTSIDE_BINDING_SCOPE): 10, **plans}),
            ("range wider than the level", stair, {stair: bind((lv("26.200"), "1", "2"), (lv("31.600"), "8", "10"))},
             {("accepted", None): 10, (d, at.AXIS_OUTSIDE_LEVEL_ZONE): 9, (a, at.OUTSIDE_BINDING_SCOPE): 1, **plans}),
            ("ranges across the stairs", stair, {stair: bind((lv("26.200"), "A", "C"), (lv("31.600"), "D", "G"))},
             {("accepted", None): 7, (d, at.MARK_NOT_ON_LEVEL_VIEW): 5, (a, at.SPLIT_ACROSS_BINDINGS): 5,
              (d, at.MARK_CONTINUES_BEYOND): 1, (d, at.BREAKS_RANGE_ORDER): 2, **plans}),
            ("two levels, one range", stair, {stair: bind((lv("26.200"), None, None), (lv("31.600"), "9", "10"))},
             {(d, "conflict"): 20, **plans}),
            ("26.200 everywhere", stair, {stair: bind((lv("26.200"), None, None))},
             {("accepted", None): 10, (d, at.BREAKS_RANGE_ORDER): 5, (d, at.MARK_CONTINUES_BEYOND): 4,
              (d, at.MARK_NOT_ON_LEVEL_VIEW): 1, **plans}),
            ("31.600 everywhere", stair, {stair: bind((lv("31.600"), None, None))},
             {("accepted", None): 9, (d, at.MARK_NOT_ON_LEVEL_VIEW): 11, **plans}),
            ("28.250 for the 9-10 stair", stair, {stair: bind((lv("26.200"), "1", "2"), (lv("28.250"), "9", "10"))},
             {("accepted", None): 10, (d, at.BREAKS_RANGE_ORDER): 5, (d, at.MARK_NOT_ON_LEVEL_VIEW): 4,
              (a, at.OUTSIDE_BINDING_SCOPE): 1, **plans}),
            ("another named level", stair, {stair: bind((lv("22.500"), None, None))}, {(d, at.NAME_DIFFERS): 20, **plans}),
            ("member level for a roof", stair, {stair: bind((lv("30.400"), None, None))}, {(d, at.ROLE_MISMATCH): 20, **plans}),
            ("member level 33.700", stair, {stair: bind((lv("33.700"), None, None))}, {(d, at.ROLE_MISMATCH): 20, **plans}),
            ("基础顶面 as -0.050", base, {base: bind((lv("-0.050"), None, None))}, {(d, at.ROLE_MISMATCH): 35}),
            ("基础顶面 as a bottom level", base, {base: bind((lv("-2.000", "底标高"), None, None))}, {(d, at.NATURE_MISMATCH): 35}),
            ("roof beams at 28.250", roof, {roof: bind((lv("28.250"), None, None))}, {(d, at.ZONE_MISMATCH): 1}),
            ("roof beams at 22.450", roof, {roof: bind((lv("22.450"), None, None))}, {(d, at.ROLE_MISMATCH): 1}),
            ("roof beams at 18.850", roof, {roof: bind((lv("18.850"), None, None))}, {(d, at.LEVEL_HAS_OWN_VIEW): 1}),
            ("29/33 9-10 as 31.600", s29, {s29: bind((lv("26.200"), "1", "2"), (lv("31.600"), "9", "10"))},
             {(a, at.VALUE_KIND_MISMATCH): 1, (d, at.CONTRADICTS_SHEET_NOTE): 1}),
            ("29/33 26.200 everywhere", s29, {s29: bind((lv("26.200"), None, None))},
             {(a, at.VALUE_KIND_MISMATCH): 1, (d, at.CONTRADICTS_SHEET_NOTE): 1}),
            ("30/33 as 28.250", s30, {s30: bind((lv("28.250"), "9", "10"))}, {(d, at.CONTRADICTS_SHEET_NOTE): 2}),
            ("30/33 as its slope number", s30, {s30: bind((lv("31.600"), "9", "10"))}, {(a, at.VALUE_KIND_MISMATCH): 2}),
            ("ranges of both directions", stair, {stair: bind((lv("26.200"), "1", "2"), (lv("31.600"), "F", "G"))},
             {(d, "conflict"): 16, (a, at.OUTSIDE_BINDING_SCOPE): 4, **plans}),
            ("several", roof, {roof: {"decision": "several", "bindings": [], "candidates": [lv("22.500"), lv("22.450")]}},
             {(a, at.SEVERAL_CANDIDATES): 1}),
            ("no match", roof, {roof: {"decision": "no_match", "bindings": [], "candidates": []}}, {(a, at.NO_MATCHING_LEVEL): 1}),
            ("bind without bindings", roof, {roof: {"decision": "bind", "bindings": [], "candidates": []}}, {(d, "value_missing"): 1}),
            ("left unanswered", roof, {roof: None}, {(a, "no_decision"): 1}),
        ]
        for label, mention, overrides, expected in cases:
            with self.subTest(label):
                outcome = run(job, scripted(a1_answer(view, overrides)))
                self.assertEqual(dict(states(outcome, units.get(mention, set()))), expected)
                self.assertEqual(a1_score(outcome)[1], {})

    def test_duplicate_mention_answers_are_dropped(self):
        job = a1_job()
        view = job.candidates.view
        stair = mention_id(view, "楼梯屋面")
        answer = a1_answer(view, {})
        answer["answers"].append({"mention_id": stair, **bind((option_id(view, "26.200"), "1", "2"))})
        outcome = run(job, scripted(answer))
        self.assertEqual(Counter(item.drop_reason for item in outcome.items if item.item_id in STAIR_ROWS)["duplicate_id"], 19)

    def test_several_keeps_only_real_options_of_the_frame(self):
        job = a1_job()
        view = job.candidates.view
        roof = mention_id(view, "屋面", "屋面梁配筋图")
        annex = next(level["id"] for level in view["levels"] if level["frame"] != mention_frame(view))
        roof_unit = "title:382C5:40502:at:zone:main"
        answer = a1_answer(view, {roof: {"decision": "several", "bindings": [], "candidates": [option_id(view, "22.500"), "L77", annex]}})
        outcome = run(job, scripted(answer))
        [item] = [item for item in outcome.items if item.item_id == roof_unit]
        self.assertEqual(item.drop_reason, at.SEVERAL_CANDIDATES)
        self.assertEqual(item.payload["candidates"], ["lv:main:22.500"])
        gap = {entry["item_id"]: entry["gap_status"] for entry in at.level_alias_overlay(outcome, job.candidates)["entries"]}
        self.assertEqual(gap[roof_unit], at.GAP_CANDIDATES)
        # Nothing real left to list: no candidates found.
        answer = a1_answer(view, {roof: {"decision": "several", "bindings": [], "candidates": ["L77", annex]}})
        outcome = run(job, scripted(answer))
        gap = {entry["item_id"]: entry["gap_status"] for entry in at.level_alias_overlay(outcome, job.candidates)["entries"]}
        self.assertEqual(gap[roof_unit], at.GAP_UNRESOLVED)

    def _renamed(self, sheet: str, name: str) -> at.LevelAliasJob:
        inputs = a1_inputs()
        mentions = tuple(
            dataclasses.replace(m, name=name, name_key=name) if m.kind == at.MENTION_TITLE and m.formal_number == sheet else m
            for m in inputs.mentions
        )
        return a1_job(inputs=dataclasses.replace(inputs, mentions=mentions))

    def _title_result(self, job, mention: str, value: str, prefix: str):
        view = job.candidates.view
        outcome = run(job, scripted(a1_answer(view, {mention: bind((option_id(view, value), None, None))})))
        [item] = [item for item in outcome.items if item.item_id.startswith(prefix)]
        return str(item.state), item.drop_reason

    def test_a_plan_title_names_a_floor(self):
        job = self._renamed("28/33", "机房")
        mention = mention_id(job.candidates.view, "机房", "屋面梁配筋图")
        self.assertEqual(self._title_result(job, mention, "30.400", "title:382C5"), ("dropped", at.ROLE_MISMATCH))

    def test_a_range_title_keeps_its_order(self):
        job = self._renamed("08/33", "底板面")
        mention = mention_id(job.candidates.view, "底板面", "基础顶面至标高7.750m柱平面定位图")
        self.assertEqual(self._title_result(job, mention, "11.500", "title:57C41"), ("dropped", at.BREAKS_RANGE_ORDER))
        self.assertEqual(self._title_result(job, mention, "4.150", "title:57C41"), ("accepted", None))

    def test_room_only_levels_are_never_bound(self):
        """7.700 holds in the 卫生间 of 19/33 only; names without 基础 / 屋面 meet no role check."""

        for name in ("夹层", "机房层", "设备层", "电梯机房", "水箱间"):
            with self.subTest(name):
                job = self._renamed("08/33", name)
                view = job.candidates.view
                mention = mention_id(view, name, "基础顶面至标高7.750m柱平面定位图")
                outcome = run(job, scripted(a1_answer(view, {mention: bind((option_id(view, "7.700"), None, None))})))
                [item] = [item for item in outcome.items if item.item_id.startswith("title:57C41")]
                self.assertEqual((str(item.state), item.drop_reason), ("abstained", at.ROOM_ONLY_LEVEL))
                self.assertEqual((item.payload["candidates"], item.payload["note"]), (["lv:main:7.700"], at.NOTE_ROOM_ONLY))
                self.assertNotIn("level_id", item.payload)
        inputs = a1_inputs()
        levels = tuple(dataclasses.replace(lv, zone_status="room_only") if lv.level_id == "lv:main:26.200" else lv for lv in inputs.levels)
        job = a1_job(inputs=dataclasses.replace(inputs, levels=levels))
        outcome = run(job, scripted(a1_golden_answer(job.candidates.view)))
        self.assertEqual(
            Counter((str(item.state), item.drop_reason) for item in outcome.items if item.item_id in STAIR_ROWS),
            Counter({("abstained", at.ROOM_ONLY_LEVEL): 10, ("accepted", None): 9}),
        )
        unplaced = [item.payload["candidates"] for item in outcome.items if item.item_id in (KZ15_ROW, KZ36_ROW)]
        self.assertEqual(unplaced, [["lv:main:31.600"]] * 2)

    def test_a_lower_end_takes_a_level_below_the_segment(self):
        """基础顶面 rows end at -0.050 above; the drawings give 基础顶面 no number, so a foundation
        level and the plans starting at it are made up here."""

        inputs = a1_inputs()
        made_up = tuple(
            at.LevelOption(f"lv:main:{value:.3f}", "main", value, (), "structural", "foundation", ("zone:main",), None, (), "one")
            for value in (-1.5, 0.5)
        )
        plans = tuple(dataclasses.replace(plan, lower_m=-1.5) if plan.formal_number == "08/33" else plan for plan in inputs.column_plans)
        lowered = dataclasses.replace(inputs, levels=inputs.levels + made_up, column_plans=plans)
        below = at.ColumnPlanLevels("57C41", "08/33", "below", "标高-3.000m至标高-1.600m柱平面定位图", (), "main", ("zone:main",), -3.0, -1.6)
        drawn_below = tuple(dataclasses.replace(placement, view_key="below") for placement in inputs.placements if placement.formal_number == "08/33")
        cases = [
            ("on the plan starting there", lowered, "-1.500", {("accepted", None): 35}),
            ("above the other end", lowered, "0.500", {("dropped", at.BREAKS_RANGE_ORDER): 35}),
            ("drawn on a plan wholly below", dataclasses.replace(
                lowered, column_plans=plans + (below,), placements=inputs.placements + drawn_below,
            ), "-1.500", {("dropped", at.MARK_CONTINUES_BEYOND): 35}),
        ]
        for label, changed, value, expected in cases:
            with self.subTest(label):
                job = a1_job(inputs=changed)
                view = job.candidates.view
                base = mention_id(view, "基础顶面")
                outcome = run(job, scripted(a1_answer(view, {base: bind((option_id(view, value), None, None))})))
                units = {unit.item_id for unit in job.candidates.context["level_alias"].mentions[base].units}
                self.assertEqual(dict(states(outcome, units)), expected)
                for item in outcome.items:
                    if str(item.state) == "accepted":
                        self.assertEqual((item.payload["end"], item.payload["elevation_kind"]), ("lower", "structural"))
                        self.assertEqual(item.payload["plan_check"]["level_views"], ["08/33 基础顶面至标高7.750m柱平面定位图"])

    def test_a_mark_is_placed_by_its_coordinates(self):
        """KZ-34 drawn 1.5 m left of axis 9 is outside 9-10 although 9 is its nearest axis."""

        inputs = a1_inputs()
        frame = next(frame for frame in inputs.frames if frame.frame_id == "main")
        x9 = frame.x_coords_mm[frame.x_labels.index("9")]
        for label, moved, expected in (
            ("1.5 m off the axis", {"x_mm": x9 - 1500.0}, ("abstained", at.OUTSIDE_BINDING_SCOPE)),
            ("0.4 m off: on the axis", {"x_mm": x9 - 400.0}, ("accepted", None)),
            ("no coordinates: the label decides", {"x_mm": None, "y_mm": None}, ("accepted", None)),
        ):
            with self.subTest(label):
                placements = tuple(
                    dataclasses.replace(placement, x_label="9", **moved) if placement.mark_key == "KZ34" else placement
                    for placement in inputs.placements
                )
                job = a1_job(inputs=dataclasses.replace(inputs, placements=placements))
                outcome = run(job, scripted(a1_golden_answer(job.candidates.view)))
                [item] = [item for item in outcome.items if item.item_id == "row:58634:5C40E:upper"]
                self.assertEqual((str(item.state), item.drop_reason), expected)

    def test_a_column_split_across_bindings_lists_their_levels(self):
        """KZ-28 stands at 9/B and 9/F: with 楼梯屋面 bound per row of axes it falls in two."""

        job = a1_job()
        view = job.candidates.view
        stair = mention_id(view, "楼梯屋面")
        answer = a1_answer(view, {stair: bind(
            (option_id(view, "31.600"), "A", "B"), (option_id(view, "26.200"), "F", "G"), (option_id(view, "28.250"), "C", "D"),
        )})
        outcome = run(job, scripted(answer))
        [unit] = [unit for unit in job.candidates.context["level_alias"].mentions[stair].units if unit.mark_key == "KZ28"]
        [item] = [item for item in outcome.items if item.item_id == unit.item_id]
        self.assertEqual((str(item.state), item.drop_reason), ("abstained", at.SPLIT_ACROSS_BINDINGS))
        self.assertEqual((item.payload["candidates"], item.payload["note"]), (["lv:main:31.600", "lv:main:26.200"], "柱位分属两个绑定的轴范围"))

    def test_an_architectural_number_counts_only_where_it_is_written(self):
        """30/33 writes 31.600 as 建筑找坡标高 on 9-10/A-B and 9-10/F-G: KZ-34 moved to 10/D takes
        it as structural; with the note limited to A-B, so do the F-G blocks of 30/33."""

        inputs = a1_inputs()
        frame = next(frame for frame in inputs.frames if frame.frame_id == "main")
        y_d = frame.y_coords_mm[frame.y_labels.index("D")]
        placements = tuple(
            dataclasses.replace(placement, y_label="D", y_mm=y_d) if placement.mark_key == "KZ34" else placement
            for placement in inputs.placements
        )
        job = a1_job(inputs=dataclasses.replace(inputs, placements=placements))
        kinds = a1_kinds(run(job, scripted(a1_golden_answer(job.candidates.view))))
        self.assertEqual(kinds.pop("row:58634:5C40E:upper"), ("structural", (), False))
        self.assertEqual(kinds, {item: kind for item, kind in GOLDEN_KINDS.items() if item != "row:58634:5C40E:upper"})

        a_b = ("zone:main:9-10/A-B",)

        def limited(said):
            return dataclasses.replace(said, zone_ids=a_b) if "3BD71" in said.handles else said

        levels = tuple(
            dataclasses.replace(level, zone_ids=a_b, said=tuple(limited(said) for said in level.said))
            if level.level_id == "lv:main:31.600:architectural" else level
            for level in inputs.levels
        )
        statements = tuple(limited(statement) for statement in inputs.sheet_statements)
        job = a1_job(inputs=dataclasses.replace(inputs, levels=levels, sheet_statements=statements))
        outcome = run(job, scripted(a1_golden_answer(job.candidates.view)))
        f_g = {item for item in KIND_CANDIDATES if item.endswith("9-10/F-G")}
        self.assertEqual(len(f_g), 2)
        self.assertEqual(
            {item: kind for item, kind in a1_kinds(outcome).items() if item in f_g}, dict.fromkeys(f_g, ("structural", (), False))
        )
        self.assertEqual(set(kind_candidates(outcome)), set(KIND_CANDIDATES) - f_g)

    def test_an_architectural_statement_counts_from_either_source(self):
        """The slope notes are sheet statements and the sources of the architectural levels:
        either alone marks the same units."""

        inputs = a1_inputs()
        cases = {
            "levels only": dataclasses.replace(
                inputs, sheet_statements=tuple(s for s in inputs.sheet_statements if s.nature != at.ARCHITECTURAL)
            ),
            "notes only": dataclasses.replace(inputs, levels=tuple(lv for lv in inputs.levels if lv.nature != at.ARCHITECTURAL)),
        }
        for label, changed in cases.items():
            with self.subTest(label):
                job = a1_job(inputs=changed)
                outcome = run(job, scripted(a1_golden_answer(job.candidates.view)))
                self.assertEqual(a1_kinds(outcome), GOLDEN_KINDS)
                self.assertEqual(kind_candidates(outcome), GOLDEN_KIND_CANDIDATES)

    def test_a_column_is_architectural_where_any_of_its_positions_is(self):
        """KZ-28 stands at 9/B first and at 9/F after: with 30/33's slope note limited to
        9-10/F-G it still takes 31.600 as architectural; KZ-23 (at 9/A only) does not."""

        inputs = a1_inputs()
        f_g = ("zone:main:9-10/F-G",)

        def limited(said):
            return dataclasses.replace(said, zone_ids=f_g) if "3BD71" in said.handles else said

        levels = tuple(
            dataclasses.replace(level, zone_ids=f_g, said=tuple(limited(said) for said in level.said))
            if level.level_id == "lv:main:31.600:architectural" else level
            for level in inputs.levels
        )
        statements = tuple(limited(statement) for statement in inputs.sheet_statements)
        first = next(placement for placement in inputs.placements if placement.mark_key == "KZ28")
        self.assertEqual((first.x_label, first.y_label), ("9", "B"))
        job = a1_job(inputs=dataclasses.replace(inputs, levels=levels, sheet_statements=statements))
        kinds = a1_kinds(run(job, scripted(a1_golden_answer(job.candidates.view))))
        stair = mention_id(job.candidates.view, "楼梯屋面")
        [unit] = [unit for unit in job.candidates.context["level_alias"].mentions[stair].units if unit.mark_key == "KZ28"]
        self.assertEqual(kinds[unit.item_id], ("architectural", (at.FLAG_ARCHITECTURAL,), True))
        self.assertEqual(kinds["row:58E20:5BD1A:upper"], ("structural", (), False))

    def test_a_title_binding_covers_its_whole_zone(self):
        """29/33 draws 1-2/A-G and 9-10/A-G: 28.250 bound over A-C covers neither zone."""

        job = a1_job()
        view = job.candidates.view
        answer = a1_answer(view, {
            mention_id(view, "楼梯、电梯机房屋面", title): bind((option_id(view, "28.250"), "A", "C"))
            for title in ("楼梯、电梯机房屋面现浇板配筋图", "楼梯、电梯机房屋面梁配筋图")
        })
        blocks = [item for item in run(job, scripted(answer)).items if item.item_id.startswith("title:25A49")]
        self.assertEqual(len(blocks), 4)
        self.assertEqual({(str(item.state), item.drop_reason) for item in blocks}, {("abstained", at.OUTSIDE_BINDING_SCOPE)})

    def test_name_bindings_keep_their_kind_and_title_place(self):
        """By name, rows group by value, axis range and kind (KZ-34 moved to 10/D takes 31.600
        as structural beside the architectural rows); a title binding keeps its drawing and
        zone (without the slope notes 30/33 takes 31.600 in both zones it draws)."""

        inputs = a1_inputs()
        frame = next(frame for frame in inputs.frames if frame.frame_id == "main")
        y_d = frame.y_coords_mm[frame.y_labels.index("D")]
        placements = tuple(
            dataclasses.replace(placement, y_label="D", y_mm=y_d) if placement.mark_key == "KZ34" else placement
            for placement in inputs.placements
        )
        job = a1_job(inputs=dataclasses.replace(inputs, placements=placements))
        overlay = at.level_alias_overlay(run(job, scripted(a1_golden_answer(job.candidates.view))), job.candidates)
        rows = {
            (b["value_text"], b["axis_from"], b["axis_to"], b["elevation_kind"]): b["handles"]
            for b in overlay["by_name"]["main:楼梯屋面"]["bindings"]
        }
        self.assertEqual(
            set(rows),
            {("26.200", "1", "2", "architectural"), ("31.600", "9", "10", "architectural"), ("31.600", "9", "10", "structural")},
        )
        self.assertEqual(rows[("31.600", "9", "10", "structural")], ["5C40E"])

        plain = dataclasses.replace(
            inputs,
            sheet_statements=tuple(s for s in inputs.sheet_statements if s.nature != at.ARCHITECTURAL),
            levels=tuple(level for level in inputs.levels if level.nature != at.ARCHITECTURAL),
        )
        job = a1_job(inputs=plain)
        overlay = at.level_alias_overlay(run(job, scripted(a1_golden_answer(job.candidates.view))), job.candidates)
        titles = [
            (b["value_text"], b["axis_from"], b["axis_to"], b["zone"])
            for b in overlay["by_name"]["main:楼梯电梯机房屋面"]["bindings"] if b["formal_number"] == "30/33"
        ]
        self.assertEqual(len(titles), 4)
        self.assertEqual(set(titles), {
            ("31.600", first, last, zone) for first, last in ((None, None), ("9", "10")) for zone in ("9-10/A-B", "9-10/F-G")
        })

    def test_a_number_r3_reads_for_the_exact_name_wins(self):
        inputs = a1_inputs()
        mentions = tuple(
            dataclasses.replace(m, exact_name_values=(30.4,)) if m.name == "楼梯屋面" else m for m in inputs.mentions
        )
        job = a1_job(inputs=dataclasses.replace(inputs, mentions=mentions))
        view = job.candidates.view
        stair = mention_id(view, "楼梯屋面")
        outcome = run(job, scripted(a1_answer(view, {stair: bind((option_id(view, "26.200"), "1", "2"))})))
        reasons = Counter(item.drop_reason for item in outcome.items if item.item_id in STAIR_ROWS)
        self.assertEqual(reasons[at.CONTRADICTS_R3], 10)


# ============================================================================= A1 replay


@NEEDS_PROJECT
class LevelAliasReplayTests(unittest.TestCase):
    def test_declared_level_answer(self):
        """The recorded max answer is the golden one; it bound 29/33 1-2 to 26.200 and 30/33 to
        31.600 as well, which stay candidates."""

        job = a1_job()
        outcome = run(job, replay())
        self.assertEqual(outcome.status, AssistStatus.COMPLETED)
        right, misuse = a1_score(outcome)
        self.assertEqual(misuse, {})
        self.assertEqual(right, set(GOLDEN))
        self.assertEqual(a1_kinds(outcome), GOLDEN_KINDS)
        self.assertEqual(kind_candidates(outcome), GOLDEN_KIND_CANDIDATES)
        reasons = {item.item_id: item.drop_reason for item in outcome.items if str(item.state) != "accepted"}
        self.assertEqual(reasons[KZ15_ROW], at.OUTSIDE_BINDING_SCOPE)
        self.assertEqual(reasons[KZ36_ROW], at.MARK_NOT_ON_PLANS)
        self.assertEqual(Counter(reasons.values())[at.NOT_STATED], 38)

    def test_off_answer_is_caught_by_the_plan_check(self):
        """The recorded thinking-off answer bound 楼梯屋面 to 31.600 everywhere and left the
        slope numbers of 29/33 1-2 and 30/33 unbound."""

        outcome = run(a1_job("off"), replay())
        right, misuse = a1_score(outcome)
        self.assertEqual(misuse, {})
        self.assertEqual(len(right), 12)
        self.assertEqual(
            Counter(item.drop_reason for item in outcome.items if str(item.state) == "dropped"),
            Counter({at.MARK_NOT_ON_LEVEL_VIEW: 11}),
        )
        self.assertEqual(
            Counter(item.drop_reason for item in outcome.items if str(item.state) == "abstained"),
            Counter({at.NO_MATCHING_LEVEL: 38, at.NOT_STATED: 4, at.OUTSIDE_BINDING_SCOPE: 2, at.MARK_NOT_ON_PLANS: 1}),
        )

    def test_overlay_shape_for_the_three_readers(self):
        job = a1_job()
        outcome = run(job, replay())
        overlay = at.level_alias_overlay(outcome, job.candidates)
        json.dumps(overlay, ensure_ascii=False)
        self.assertEqual(overlay["task_id"], at.LEVEL_ALIAS_TASK_ID)
        self.assertEqual(len(overlay["entries"]), 68)
        self.assertEqual(len({entry["item_id"] for entry in overlay["entries"]}), 68)
        records = {proposal.record_id for proposal in outcome.proposals()}
        entries = {entry["item_id"]: entry for entry in overlay["entries"]}
        for item_id, entry in entries.items():
            accepted = entry["state"] == "accepted"
            self.assertEqual(entry["assist_ref"] in records, accepted)
            self.assertEqual(entry["gap_status"] == at.GAP_PROPOSAL, accepted)
            self.assertEqual(entry["provenance"], "llm_assisted" if accepted else None)
            if accepted:
                self.assertEqual(entry["level_id"], GOLDEN[item_id])
                self.assertEqual((entry["elevation_kind"], tuple(entry["flags"])), GOLDEN_KINDS[item_id][:2])
        self.assertEqual(entries[f"row:38616:{STAIR_26[0]}:upper"]["kind_statements"], [
            {"formal_number": "29/33", "text": "1-2轴楼梯电梯屋面为建筑找坡标高26.200", "handles": ["3B62C"]},
        ])
        for item_id, level in KIND_CANDIDATES.items():
            entry = entries[item_id]
            self.assertEqual((entry["gap_status"], entry["reason"], entry["level_id"]), (at.GAP_CANDIDATES, at.VALUE_KIND_MISMATCH, None))
            self.assertEqual((entry["candidates"], entry["note"]), ([level], KIND_NOTE))
        stair = overlay["by_name"]["main:楼梯屋面"]
        self.assertEqual(stair["gap_statuses"], {at.GAP_PROPOSAL: 19, at.GAP_CANDIDATES: 2})
        for item_id in (KZ15_ROW, KZ36_ROW):
            self.assertEqual(sorted(entries[item_id]["candidates"]), ["lv:main:26.200", "lv:main:31.600"])
        bindings = {(b["value_text"], b["axis_from"], b["axis_to"]): b for b in stair["bindings"]}
        self.assertEqual(set(bindings), {("26.200", "1", "2"), ("31.600", "9", "10")})
        self.assertEqual(sorted(bindings[("26.200", "1", "2")]["handles"]), sorted(STAIR_26))
        self.assertEqual(bindings[("31.600", "9", "10")]["drawings"], ["11/33", "13/33"])
        for binding in bindings.values():
            self.assertIn(binding["assist_ref"], records)
            self.assertEqual(
                (binding["unit"], binding["elevation_kind"], binding["flags"]),
                (at.UNIT_SCHEDULE_ROW, "architectural", [at.FLAG_ARCHITECTURAL]),
            )
        # A title binding holds on its own drawing and zone: 30/33's 31.600 never joins it.
        titles = overlay["by_name"]["main:楼梯电梯机房屋面"]
        self.assertEqual(titles["gap_statuses"], {at.GAP_CANDIDATES: 6, at.GAP_PROPOSAL: 2})
        self.assertEqual(
            [(b["value_text"], b["elevation_kind"], b["drawing_id"], b["formal_number"], b["zone_id"], b["zone"]) for b in titles["bindings"]],
            [("28.250", "structural", "25A49", "29/33", "zone:main:9-10/A-G", "9-10/A-G")],
        )
        roof = overlay["by_name"]["main:屋面"]
        self.assertEqual([(b["value_text"], b["formal_number"], b["zone"]) for b in roof["bindings"]], [("22.500", "28/33", "1-10/A-G")])
        base = overlay["by_name"]["main:基础顶面"]
        self.assertEqual((base["accepted"], base["bindings"], base["gap_statuses"]), (0, [], {at.GAP_NOT_STATED: 37}))

    def test_provider_unavailable_means_no_assist(self):
        job = a1_job()
        for provider in (None, LLMProviderAdapter.deepseek(model=MODEL, available=lambda: False)):
            outcome = run(job, provider)
            self.assertEqual(outcome.status, AssistStatus.UNAVAILABLE)
            self.assertEqual(outcome.items, ())
            overlay = at.level_alias_overlay(outcome, job.candidates)
            self.assertEqual({entry["state"] for entry in overlay["entries"]}, {at.GAP_NOT_RUN})
            self.assertEqual({entry["assist_ref"] for entry in overlay["entries"]}, {None})

    def test_missing_sample_fails(self):
        with self.assertRaises(ReplayMiss):
            run(a1_job("high"), replay_only())


# ============================================================================= A2


@NEEDS_PROJECT
class NoteClauseInputTests(unittest.TestCase):
    def test_reader_leaves_no_clause_unparsed_on_this_project(self):
        port = project_port()
        asked = {
            drawing: at.note_clause_builder(types.SimpleNamespace(entities=port, drawing_id=drawing))
            for drawing in port.drawing_ids()
        }
        self.assertEqual({drawing for drawing, candidates in asked.items() if candidates is not None}, set())

    def test_trigger_sentences(self):
        for drawing, golden in A2_GOLDEN.items():
            with self.subTest(drawing):
                self.assertEqual(len(trigger_clauses(drawing)), len(golden))

    def test_candidates_are_pure_and_carry_no_handles(self):
        first, second = a2_job("25A49"), a2_job("25A49")
        self.assertEqual(first.candidates.view, second.candidates.view)
        view = first.candidates.view
        self.assertIsNone(find_prompt_leak(view))
        text = json.dumps(view, ensure_ascii=False)
        for marker in ("cad:", "3B62C", "3BD3C", "3B62E"):
            self.assertNotIn(marker, text)
        self.assertEqual(view["views"][0]["axes"], "1 2 9 10 | A B F G")
        self.assertEqual([clause["id"] for clause in view["clauses"]], ["c1", "c2", "c3"])

    def test_one_call_per_drawing(self):
        with self.assertRaises(ValueError):
            at.note_clause_candidates([*slab_views("25A49"), *slab_views("25D9A")])


@NEEDS_PROJECT
class NoteClauseVerifyTests(unittest.TestCase):
    def test_golden_splits_are_accepted(self):
        for drawing, clauses in A2_SCRIPTED.items():
            with self.subTest(drawing):
                outcome = run(a2_job(drawing), scripted(a2_answer(clauses)))
                self.assertEqual(outcome.status, AssistStatus.COMPLETED)
                self.assertEqual(a2_parts(outcome), A2_GOLDEN[drawing])

    def test_scope_this_drawing_does_not_show_stays_unlocated(self):
        outcome = run(a2_job("239FD"), scripted(a2_answer(A2_SCRIPTED["239FD"])))
        [item] = [item for item in outcome.items if item.item_id == "c1"]
        self.assertEqual(item.payload["clause_text"], "结构标高:卫生间:7.700")
        self.assertEqual((item.payload["binding"], item.payload["labels_missing"]), ("scope_unlocated", ["卫生间"]))
        self.assertIn("scope_unlocated", item.flags)
        self.assertNotIn("axis_range", item.payload)

    def test_values_keep_their_written_form(self):
        outcome = run(a2_job("24781"), scripted(a2_answer(A2_SCRIPTED["24781"])))
        items = {item.item_id: item.payload for item in outcome.items}
        self.assertEqual((items["c1"]["low"], items["c1"]["high"], items["c1"]["value"]), (22.5, 23.0, None))
        self.assertEqual(items["c1#2"]["value"], 120.0)
        outcome = run(a2_job("25A49"), scripted(a2_answer(A2_SCRIPTED["25A49"])))
        items = {item.item_id: item.payload for item in outcome.items}
        self.assertEqual(items["c2"]["axis_range"], {"labels": ["9", "10"], "orientation": "x"})
        self.assertTrue(items["c2"]["applies"])
        self.assertEqual(items["c1"]["elevation_kind"], "architectural_slope")
        self.assertFalse(items["c1"]["applies"])
        [item] = self._synthetic("24781", "屋面标高见22.500～23.000", [part("top_elevation", "22.500～23.000")])
        self.assertEqual((item.payload["value_text"], item.payload["low"], item.payload["high"]), ("22.500～23.000", 22.5, 23.0))

    def test_folded_numbers_are_read_as_numbers(self):
        """Full-width digits and the minus signs U+2212 / U+FF0D pass the shared checks folded;
        the number is read the same way, so the drawing's answer is not lost to a verify error."""

        rest = part("top_elevation", "0.000", "default", ["其余"])
        cases = [
            ("25A49", "1-2轴板面结构标高２６．２００", [part("top_elevation", "２６．２００", "axis_range", ["1-2轴"], "1", "2")], 26.2),
            ("42685", "卫生间板面标高\u22120.050,其余板面标高0.000", [part("top_elevation", "\u22120.050", "room", ["卫生间"]), rest], -0.05),
            ("42685", "卫生间板面标高\uff0d0.050,其余板面标高0.000", [part("top_elevation", "\uff0d0.050", "room", ["卫生间"]), rest], -0.05),
            ("24781", "屋面标高见22.500\u221223.000", [part("top_elevation", "22.500\u221223.000")], 22.5),
            ("239FD", "现浇板厚均为１２０", [part("slab_thickness", "１２０")], 120.0),
        ]
        for drawing, text, parts, number in cases:
            with self.subTest(text):
                [view] = slab_views(drawing)
                clause = at.NoteClauseInput(text=text, handles=("FFFF1",), view_key=view.key, origin="evaluation")
                outcome = run(a2_job(drawing, clauses=[clause]), scripted(a2_answer({"c1": parts})))
                self.assertEqual(outcome.status, AssistStatus.COMPLETED)
                self.assertEqual([str(item.state) for item in outcome.items], ["accepted"] * len(parts))
                item = outcome.items[0]
                self.assertEqual((item.payload["value_text"], item.payload["low"]), (parts[0]["value_text"], number))

    def test_wrong_splits_are_dropped_with_their_reason(self):
        d, a = "dropped", "abstained"
        cases = [
            ("fake clause id", "239FD", {"c9": [part("top_elevation", "7.700")]}, [("stray:1:1", d, "unknown_id")]),
            ("fake number", "239FD", {"c1": [part("top_elevation", "7.070", "room", ["卫生间"])]}, [("c1", d, "value_not_verbatim")]),
            ("number with unit", "239FD", {"c3": [part("slab_thickness", "140mm")]}, [("c3", d, "value_pattern_mismatch")]),
            ("one end of a range", "24781", {"c1": [part("top_elevation", "22.500")]}, [("c1", d, "value_not_verbatim")]),
            ("fake range", "24781", {"c1": [part("top_elevation", "22.500-23.500")]}, [("c1", d, "value_not_verbatim")]),
            ("other end of a range", "24781", {"c1": [part("top_elevation", "23.000")]}, [("c1", d, "value_not_verbatim")]),
            ("invented axes", "239FD", {"c1": [part("top_elevation", "7.700", "axis_range", ["1-2轴"], "1", "2")]},
             [("c1", d, at.SCOPE_NOT_VERBATIM)]),
            ("room value as default", "239FD", {"c1": [part("top_elevation", "7.700")]}, [("c1", d, at.SCOPE_NOT_DEFAULT)]),
            ("rooms as default", "24781", {"c2": [part("top_elevation", "22.450")]}, [("c2", d, at.SCOPE_NOT_DEFAULT)]),
            ("axis value as default", "25A49", {"c1": [part("top_elevation", "26.200")]}, [("c1", d, at.SCOPE_NOT_DEFAULT)]),
            ("axis range not written", "25A49", {"c2": [part("top_elevation", "28.250", "axis_range", ["9-11轴"], "9", "11")]},
             [("c2", d, at.SCOPE_NOT_VERBATIM)]),
            ("axes beyond the written range", "25A49", {"c2": [part("top_elevation", "28.250", "axis_range", ["9-10轴"], "9", "11")]},
             [("c2", d, "axis_not_in_evidence")]),
            ("axis range incomplete", "25A49", {"c2": [part("top_elevation", "28.250", "axis_range", ["9-10轴"], "9", None)]},
             [("c2", d, at.AXIS_RANGE_INCOMPLETE)]),
            ("room not verbatim", "239FD", {"c1": [part("top_elevation", "7.700", "room", ["厕所"])]}, [("c1", d, at.SCOPE_NOT_VERBATIM)]),
            ("room missing", "239FD", {"c1": [part("top_elevation", "7.700", "room", [])]}, [("c1", d, at.SCOPE_MISSING)]),
            ("duplicate part", "239FD", {"c2": [part("top_elevation", "7.750", "default", ["其余"])] * 2},
             [("c2", "accepted", None), ("c2#2", d, "duplicate_id")]),
            ("other quantity", "24781", {"c1": [part("other", "22.500-23.000")]}, [("c1", a, at.NOT_A_SLAB_VALUE)]),
            ("other scope", "24781", {"c2": [part("top_elevation", "22.450", "other", ["电梯机房"])]}, [("c2", a, at.SCOPE_OTHER)]),
            ("no value", "24781", {"c2": [part("top_elevation", None, "room", ["电梯机房"])]}, [("c2", d, "value_missing")]),
            ("thickness as elevation", "25D9A", {"c2": [part("top_elevation", "120")]}, [("c2", d, "value_pattern_mismatch")]),
            ("elevation as thickness", "25D9A", {"c1": [part("slab_thickness", "31.600", "axis_range", ["9-10轴"], "9", "10")]},
             [("c1", d, "value_pattern_mismatch")]),
            ("fake thickness", "25D9A", {"c2": [part("slab_thickness", "150")]}, [("c2", d, "value_not_verbatim")]),
        ]
        for label, drawing, clauses, expected in cases:
            with self.subTest(label):
                outcome = run(a2_job(drawing), scripted(a2_answer(clauses)))
                shown = [(item.item_id, str(item.state), item.drop_reason) for item in outcome.items if item.drop_reason != "no_decision"]
                self.assertEqual(shown, expected)

    def test_duplicate_clause_answers_are_dropped(self):
        answer = {"clauses": [{"clause_id": "c1", "parts": A2_SCRIPTED["239FD"]["c1"]}] * 2}
        outcome = run(a2_job("239FD"), scripted(answer))
        self.assertEqual([(item.item_id, item.drop_reason) for item in outcome.items if item.item_id == "c1"], [("c1", "duplicate_id")])

    def _synthetic(self, drawing: str, text: str, parts: list[dict]):
        [view] = slab_views(drawing)
        clause = at.NoteClauseInput(text=text, handles=("FFFF1",), view_key=view.key, origin="evaluation")
        outcome = run(a2_job(drawing, clauses=[clause]), scripted(a2_answer({"c1": parts})))
        return [item for item in outcome.items if item.item_id.startswith("c1")]

    def test_relative_elevation_keeps_its_base(self):
        [item] = self._synthetic("239FD", "卫生间板面标高为H-0.050", [part("top_elevation", "H-0.050", "room", ["卫生间"])])
        self.assertEqual(str(item.state), "accepted")
        self.assertEqual((item.payload["relative_to"], item.payload["relative_delta_m"]), ("H", -0.05))
        self.assertIsNone(item.payload["value"])
        self.assertFalse(item.payload["applies"])
        [item] = self._synthetic("239FD", "卫生间板面标高为H-0.050", [part("top_elevation", "-0.050", "room", ["卫生间"])])
        self.assertEqual((str(item.state), item.drop_reason), ("dropped", at.RELATIVE_WITHOUT_BASE))
        [item] = self._synthetic("239FD", "卫生间板面标高为H-0.050", [part("top_elevation", "H-0.100", "room", ["卫生间"])])
        self.assertEqual((str(item.state), item.drop_reason), ("dropped", "value_not_verbatim"))

    def test_default_scope_is_judged_on_the_part_holding_the_value(self):
        [item] = self._synthetic("239FD", "除卫生间外其余板面标高7.750", [part("top_elevation", "7.750", "default", ["其余"])])
        self.assertEqual((str(item.state), item.payload["binding"]), ("accepted", "default"))
        items = self._synthetic("239FD", "现浇板厚120,电梯机房板面标高7.800", [
            part("slab_thickness", "120"), part("top_elevation", "7.800", "room", ["电梯机房"]),
        ])
        self.assertEqual([(str(item.state), item.payload["binding"]) for item in items], [("accepted", "default"), ("accepted", "scope_unlocated")])

    def test_implausible_thickness_is_flagged(self):
        [item] = self._synthetic("239FD", "现浇板厚均为450", [part("slab_thickness", "450")])
        self.assertEqual(str(item.state), "accepted")
        self.assertIn("implausible_thickness", item.flags)

    def test_kind_comes_from_the_piece_holding_the_value(self):
        """The kind words next to the number decide; else the clause's only slope method."""

        cases = [
            ("25A49", "9-10轴楼梯电梯楼面结构标高28.250,屋面建筑找坡",
             [part("top_elevation", "28.250", "axis_range", ["9-10轴"], "9", "10")], [("structural", True)]),
            ("25A49", "1-2轴楼梯电梯屋面为建筑找坡标高26.200;9-10轴楼梯电梯楼面结构标高28.250",
             [part("top_elevation", "26.200", "axis_range", ["1-2轴"], "1", "2"),
              part("top_elevation", "28.250", "axis_range", ["9-10轴"], "9", "10")],
             [("architectural_slope", False), ("structural", True)]),
            ("24781", "屋面结构找坡,屋面标高见22.500～23.000", [part("top_elevation", "22.500～23.000")], [("structural_slope", True)]),
            ("24781", "屋面找坡,屋面标高22.500", [part("top_elevation", "22.500")], [("unspecified", False)]),
            ("24781", "电梯井标高22.500,屋面结构找坡,建筑找坡",
             [part("top_elevation", "22.500", "room", ["电梯井"])], [("unspecified", False)]),
        ]
        for drawing, text, parts, expected in cases:
            with self.subTest(text):
                items = self._synthetic(drawing, text, parts)
                self.assertEqual([str(item.state) for item in items], ["accepted"] * len(parts))
                self.assertEqual([(item.payload["elevation_kind"], item.payload["applies"]) for item in items], expected)
        [item] = self._synthetic("24781", "电梯井标高22.500,屋面结构找坡,局部建筑找坡", [part("top_elevation", "22.500", "room", ["电梯井"])])
        self.assertEqual((str(item.state), item.drop_reason), ("abstained", at.WORDS_AFTER_VALUE))

    def test_scope_and_value_are_read_where_the_value_is_written(self):
        """The reviews' clauses: a scope belongs to the number written after it and is the whole
        place written there; 均为 / 所有 make no default, and a default has only the floor's own
        words around it; …台 / …梯 / …道 / …篷 rooms, 局部 and A轴-C轴 are places; the quantity
        word stands before the number; a beam, column, wall, slab bottom or cushion value is no
        slab value; a difference or a value on a second base is no elevation; 分别 pairs are
        not checked; a number no part answers holds the clause back. The confirmation's 20
        wrong answers on real A2 inputs follow 1-2轴/A-C轴."""

        d, ok = "dropped", ("accepted", None)
        unanswered = ("abstained", at.NUMBER_UNANSWERED)
        stair = "1-2轴楼梯电梯屋面为建筑找坡标高26.200;9-10轴楼梯电梯楼面结构标高28.250"
        toilet = "卫生间板面标高7.700,其余板面结构标高7.750"
        cases = [
            ("239FD", toilet, [part("top_elevation", "7.750", "room", ["卫生间"]), part("top_elevation", "7.700", "default", ["其余"])],
             [(d, at.SCOPE_NOT_PAIRED), (d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", toilet, [part("top_elevation", "7.700", "room", ["卫生间"]), part("top_elevation", "7.750", "default", ["其余"])],
             [ok, ok]),
            ("25A49", stair, [part("top_elevation", "28.250", "axis_range", ["1-2轴"], "1", "2"),
                              part("top_elevation", "26.200", "axis_range", ["9-10轴"], "9", "10")],
             [(d, at.SCOPE_NOT_PAIRED), (d, at.SCOPE_NOT_PAIRED)]),
            ("25A49", stair, [part("top_elevation", "28.250", "axis_range", [], "1", "2")], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "卫生间、厨房板面标高均为7.700", [part("top_elevation", "7.700")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "所有卫生间板面标高7.700", [part("top_elevation", "7.700")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "局部板面标高7.700", [part("top_elevation", "7.700")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "屋面结构找坡,局部建筑找坡标高22.500", [part("top_elevation", "22.500")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "阳台板面标高7.720", [part("top_elevation", "7.720")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "楼梯平台板厚100", [part("slab_thickness", "100")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "走道板面结构标高7.730", [part("top_elevation", "7.730")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "雨篷板厚100", [part("slab_thickness", "100")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "A轴-C轴范围板厚150", [part("slab_thickness", "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "1轴至3轴之间板厚150", [part("slab_thickness", "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "1-2轴卫生间7.650,其余卫生间板面标高7.700", [part("top_elevation", "7.700")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "除卫生间外板面标高7.750", [part("top_elevation", "7.750")], [ok]),
            ("239FD", "现浇板厚均为120,梁宽200", [part("slab_thickness", "200")], [(d, at.QUANTITY_WORD_MISSING)]),
            ("239FD", "现浇板厚均为120,梁宽200", [part("slab_thickness", "120")], [unanswered]),
            ("239FD", "板厚:卫生间100,其余120", [part("slab_thickness", "100", "room", ["卫生间"]), part("slab_thickness", "120", "default", ["其余"])],
             [ok, ok]),
            ("239FD", "现浇板厚1200", [part("slab_thickness", "1200")], [(d, "value_pattern_mismatch")]),
            ("239FD", "梁顶标高7.700", [part("top_elevation", "7.700")], [(d, at.BEAM_TOP_ELEVATION)]),
            ("239FD", "卫生间板面比楼面低0.050", [part("top_elevation", "0.050", "room", ["卫生间"])], [(d, at.RELATIVE_WITHOUT_BASE)]),
            ("239FD", "卫生间降板0.050", [part("top_elevation", "0.050", "room", ["卫生间"])], [(d, at.RELATIVE_WITHOUT_BASE)]),
            ("239FD", "卫生间板面标高高出楼面0.050", [part("top_elevation", "0.050", "room", ["卫生间"])], [(d, at.RELATIVE_WITHOUT_BASE)]),
            ("42685", "卫生间H-0.050,其余板面标高-0.050", [part("top_elevation", "-0.050", "default", ["其余"])], [unanswered]),
            ("42685", "卫生间H-0.050,其余板面标高-0.050",
             [part("top_elevation", "H-0.050", "room", ["卫生间"]), part("top_elevation", "-0.050", "default", ["其余"])], [ok, ok]),
            ("239FD", "板面标高7.700(卫生间)", [part("top_elevation", "7.700")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "除楼梯间外板厚120(阳台100)", [part("slab_thickness", "120")], [unanswered]),
            ("239FD", "除楼梯间外板厚120(阳台100)", [part("slab_thickness", "120"), part("slab_thickness", "100", "room", ["阳台"])],
             [unanswered, (d, at.QUANTITY_WORD_MISSING)]),
            ("239FD", "除楼梯间外板厚120,阳台板厚100", [part("slab_thickness", "120"), part("slab_thickness", "100", "room", ["阳台"])], [ok, ok]),
            ("239FD", "楼梯板厚120", [part("slab_thickness", "120")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "梁顶标高7.700,卫生间板面标高7.700", [part("top_elevation", "7.700")], [(d, at.BEAM_TOP_ELEVATION)]),
            ("239FD", "其余板h=120", [part("slab_thickness", "120")], [ok]),
            ("239FD", "梁宽200,其余7.750", [part("top_elevation", "7.750")], [(d, at.QUANTITY_WORD_MISSING)]),
            ("239FD", "卫生间板面低0.050", [part("top_elevation", "0.050", "room", ["卫生间"])], [(d, at.RELATIVE_WITHOUT_BASE)]),
            ("239FD", "卫生间、厨房板面标高分别为7.700、7.650", [part("top_elevation", "7.700", "room", ["厨房"])],
             [("abstained", at.RESPECTIVE_SCOPES)]),
            ("25A49", "1-2轴、9-10轴板面标高分别为26.200、28.250", [part("top_elevation", "26.200", "axis_range", ["1-2轴"], "1", "2")],
             [("abstained", at.RESPECTIVE_SCOPES)]),
            ("239FD", "1-2轴/A-C轴范围板厚150", [part("slab_thickness", "150", "axis_range", ["1-2轴"], "1", "2")], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "A-C轴、1-3轴范围板厚150", [part("slab_thickness", "150", "axis_range", ["1-3轴"], "1", "3")], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "卫生间板面标高为楼面标高-0.050", [part("top_elevation", "-0.050", "room", ["卫生间"])], [(d, at.RELATIVE_WITHOUT_BASE)]),
            ("239FD", "卫生间板面标高为本层标高-0.050", [part("top_elevation", "-0.050", "room", ["卫生间"])], [(d, at.RELATIVE_WITHOUT_BASE)]),
            ("239FD", "卫生间板面标高-0.050(相对本层楼面)", [part("top_elevation", "-0.050", "room", ["卫生间"])], [(d, at.RELATIVE_WITHOUT_BASE)]),
            ("239FD", "卫生间板面标高0.050(低于楼面)", [part("top_elevation", "0.050", "room", ["卫生间"])], [(d, at.RELATIVE_WITHOUT_BASE)]),
            ("239FD", "卫生间板面结构标高为楼面结构标高-0.050", [part("top_elevation", "-0.050", "room", ["卫生间"])],
             [(d, at.RELATIVE_WITHOUT_BASE)]),
            ("239FD", "卫生间板面标高H-50", [part("top_elevation", "H-50", "room", ["卫生间"])], [(d, "value_pattern_mismatch")]),
            ("239FD", "板面标高7.750,梁面标高7.700", [part("top_elevation", "7.700")], [(d, at.OTHER_MEMBER_VALUE)]),
            ("239FD", "梁面结构标高7.700", [part("top_elevation", "7.700")], [(d, at.OTHER_MEMBER_VALUE)]),
            ("239FD", "板底结构标高7.630", [part("top_elevation", "7.630")], [(d, at.OTHER_MEMBER_VALUE)]),
            ("239FD", "柱顶结构标高26.200", [part("top_elevation", "26.200")], [(d, at.OTHER_MEMBER_VALUE)]),
            ("239FD", "女儿墙顶结构标高23.700", [part("top_elevation", "23.700")], [(d, at.OTHER_MEMBER_VALUE)]),
            ("239FD", "板底标高7.630", [part("top_elevation", "7.630")], [(d, at.OTHER_MEMBER_VALUE)]),
            ("239FD", "现浇板h=120,墙厚200", [part("slab_thickness", "200")], [(d, at.OTHER_MEMBER_VALUE)]),
            ("239FD", "现浇板h=120,垫层厚100", [part("slab_thickness", "100")], [(d, at.OTHER_MEMBER_VALUE)]),
            ("239FD", "悬挑板h=150,其余h=120", [part("slab_thickness", "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "人防区h=250", [part("slab_thickness", "250")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "主楼h=180,裙房h=120", [part("slab_thickness", "180")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "标高:卫生间为楼面标高-0.050", [part("top_elevation", "-0.050", "room", ["卫生间"])], [(d, at.RELATIVE_WITHOUT_BASE)]),
            ("239FD", "卫生间结构标高=建筑标高-0.050", [part("top_elevation", "-0.050", "room", ["卫生间"])], [(d, at.RELATIVE_WITHOUT_BASE)]),
            ("239FD", "卫生间板面标高比楼面低0.050-0.100", [part("top_elevation", "0.050-0.100", "room", ["卫生间"])],
             [(d, at.RELATIVE_WITHOUT_BASE)]),
            ("239FD", "标高:梁顶7.700", [part("top_elevation", "7.700", "room", ["梁顶"])], [(d, at.BEAM_TOP_ELEVATION)]),
            ("239FD", "梁顶标高:7.700", [part("top_elevation", "7.700")], [(d, at.BEAM_TOP_ELEVATION)]),
            ("239FD", "B区卫生间板面标高7.700", [part("top_elevation", "7.700", "room", ["卫生间"])], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "1轴至3轴之间板厚150", [part("slab_thickness", "150", "axis_range", ["1轴至3轴"], "1", "3")], [ok]),
            ("239FD", "其余悬挑板h=150", [part("slab_thickness", "150", "default", ["其余"])], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "LB1板厚150", [part("slab_thickness", "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "屋面找坡最低点标高22.500", [part("top_elevation", "22.500")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "1-2轴卫生间板面标高7.650", [part("top_elevation", "7.650", "room", ["卫生间"])], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "1-2轴阳台板面标高7.700", [part("top_elevation", "7.700", "axis_range", ["1-2轴"], "1", "2")], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "1-2轴走道板面标高7.700", [part("top_elevation", "7.700", "axis_range", ["1-2轴"], "1", "2")], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "1-2轴雨篷板面标高7.700", [part("top_elevation", "7.700", "axis_range", ["1-2轴"], "1", "2")], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "卫生间板面标高7.700,板面标高7.750", [part("top_elevation", "7.750", "room", ["卫生间"])], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "1-2轴板面标高26.200,板面标高28.250", [part("top_elevation", "28.250", "axis_range", [], "1", "2")],
             [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "卫生间板面标高7.700(1-2轴)", [part("top_elevation", "7.700", "room", ["卫生间"])], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "其余卫生间板面标高7.700", [part("top_elevation", "7.700", "room", ["卫生间"])], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "屋面结构找坡,局部建筑找坡,电梯井标高22.500", [part("top_elevation", "22.500", "room", ["电梯井"])],
             [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "卫生间(含前室(走道))板面标高7.700", [part("top_elevation", "7.700", "room", ["卫生间"])], [ok]),
            ("239FD", "板厚120(卫生间100)", [part("slab_thickness", "120")], [unanswered]),
            ("239FD", "板面标高7.750(局部7.700)", [part("top_elevation", "7.750")], [unanswered]),
            ("239FD", "板面标高7.750,局部板面标高7.700", [part("top_elevation", "7.750"), part("top_elevation", "7.700", "room", ["局部"])],
             [unanswered, (d, at.SCOPE_NOT_PLACE)]),
            ("239FD", "其余部分板厚120", [part("slab_thickness", "120", "default", ["其余部分"])], [ok]),
            ("239FD", "楼梯间以外板厚120", [part("slab_thickness", "120")], [ok]),
            ("239FD", "卫生间板面标高=7.700", [part("top_elevation", "7.700", "room", ["卫生间"])], [ok]),
            ("239FD", "卫生间、厨房板面标高均为7.700", [part("top_elevation", "7.700", "room", ["卫生间", "厨房"])], [ok]),
            ("239FD", "梁顶与板顶平齐,卫生间板面标高7.700", [part("top_elevation", "7.700", "room", ["卫生间"])], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "除卫生间、厨房、阳台、楼梯间、电梯间、设备间、管道井、前室、走道外,板面标高均为7.750",
             [part("top_elevation", "7.750")], [ok]),
            ("25A49", "1-2轴板面标高26.200", [part("top_elevation", "26.200", "axis_range", [], "1", "2")], [ok]),
        ]
        self._table(cases)

    def _table(self, cases):
        for drawing, text, parts, expected in cases:
            with self.subTest(drawing=drawing, text=text, values=[p["value_text"] for p in parts]):
                items = self._synthetic(drawing, text, parts)
                self.assertEqual([(str(item.state), item.drop_reason) for item in items], expected)

    def test_everything_written_for_the_value_is_explained_by_the_answer(self):
        """The whitelist: once the answered place, 其余 / 未注明 / 除…外, (含…) brackets, the
        value's unit, the floor's own words and punctuation are taken out of what is written
        for the value — its piece and the pieces without a number before it — nothing may
        remain. An axis part's scope texts are not taken out, only its axes and a 至 / 到
        joining two of them; 图示 / 之间 / 范围 name an area a default does not cover (but
        本图范围); 楼面 is another level on a roof's plan (24781 主屋面…), 屋面 on any other,
        顶板 unless the title names 顶板 / 屋面 / 屋顶; a member word before 板 makes a member
        slab; a symbol in brackets or a lone + or / marks an area. The confirmations' wrong
        answers, then what is held back since (a number no part answers, another level, a
        member, a room scope that is no place), then what may stay unsaid."""

        d, ok = "dropped", ("accepted", None)
        K, E = "slab_thickness", "top_elevation"
        unanswered = ("abstained", at.NUMBER_UNANSWERED)
        cases = [
            ("239FD", "楼板厚度除注明外均为120,跨度大于4.5m的板厚为150", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "楼板厚度除注明外均为120,跨度大于4.5m的板厚为150", [part(K, "120")], [unanswered]),
            ("239FD", "现浇板h=150(跨度大于4.5m)", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "现浇板h=150(跨度≥4.5m的板)", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "现浇板厚120(跨度大于4.2m的板厚150)", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "现浇板厚120(跨度大于4.2m的板厚150)", [part(K, "120")], [unanswered]),
            ("239FD", "其余跨度大于4m的板厚150", [part(K, "150", "default", ["其余"])], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "跨度4.5m以内板厚120", [part(K, "120")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "短跨跨度≥3.9m板厚h=130", [part(K, "130")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "跨度大于4.5m的板,板厚150", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "板厚150,跨度大于4.5m时", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "跨度大于4500mm的板,板厚150", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "跨度4.5m以上的板,板厚150", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "板厚150(板跨≥4.2m),其余120", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "图中▲板厚150", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "图中(※)板厚150", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "个别板面标高7.700", [part(E, "7.700")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "卫生间,厨房板面标高7.700", [part(E, "7.700")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "卫生间,厨房板面标高7.700", [part(E, "7.700", "room", ["厨房"])], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "降板区板面标高H-0.050", [part(E, "H-0.050")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("25A49", "楼梯电梯屋面板面标高26.200", [part(E, "26.200")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "梁顶与板顶平齐,板面标高7.750", [part(E, "7.750")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "1-2轴悬挑板h=150", [part(K, "150", "axis_range", ["1-2轴"], "1", "2")], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "1-2轴洞口周边板厚150", [part(K, "150", "axis_range", ["1-2轴"], "1", "2")], [(d, at.SCOPE_NOT_PAIRED)]),
            ("25D9A", "1-2轴楼梯间板面结构标高26.200", [part(E, "26.200", "axis_range", ["1-2轴"], "1", "2")], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "卫生间板面标高7.700(1-2轴共3间)", [part(E, "7.700", "room", ["卫生间"])], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "卫生间板面标高7.700(共2处)", [part(E, "7.700", "room", ["卫生间"])], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "卫生间、厨房板面标高依次为7.700、7.650", [part(E, "7.700", "room", ["厨房"])], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "1-2轴、A-C轴板厚依次为150、180", [part(K, "150", "axis_range", ["A-C轴"], "A", "C")], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "卫生间、空调板板面标高依次为7.700、7.650", [part(E, "7.700", "room", ["空调板"])], [(d, at.SCOPE_NOT_PLACE)]),
            ("239FD", "板厚=150,跨度大于4500时", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "板厚150,板跨≥4200时", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "1-2轴悬挑板h=150", [part(K, "150", "axis_range", ["1-2轴悬挑板"], "1", "2")], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "1-2轴卫生间板面标高7.700", [part(E, "7.700", "axis_range", ["1-2轴卫生间"], "1", "2")], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "1轴至3轴悬挑板厚150", [part(K, "150", "axis_range", ["1轴至3轴悬挑板"], "1", "3")], [(d, at.SCOPE_NOT_PAIRED)]),
            ("25A49", "1-2轴至楼梯板厚120", [part(K, "120", "axis_range", [], "1", "2")], [(d, at.SCOPE_NOT_PAIRED)]),
            ("25A49", "1-2轴至电梯机房板厚120", [part(K, "120", "axis_range", [], "1", "2")], [(d, at.SCOPE_NOT_PAIRED)]),
            ("25A49", "1-2轴电梯机房板厚120", [part(K, "120", "axis_range", [], "1", "2")], [ok]),
            ("239FD", "图示范围内板厚=150", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "图中范围内板厚=150", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "图示板厚=150", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "范围内板面标高7.700", [part(E, "7.700")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("24781", "楼面板厚=100", [part(K, "100")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("24781", "其余楼面板厚100", [part(K, "100", "default", ["其余"])], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "图中(+)板厚=150", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "图中[ ]板厚=150", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "图中【】板厚=150", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "图中/板厚=150", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "图中+板厚=150", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "板厚=150(+)", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            # held back since
            ("239FD", "板厚120mm(卫生间100mm)", [part(K, "120")], [unanswered]),
            ("239FD", "板厚120mm(卫生间100mm)", [part(K, "120"), part(K, "100", "room", ["卫生间"])], [unanswered, (d, at.QUANTITY_WORD_MISSING)]),
            ("239FD", "LB1、LB2板厚150,其余板厚120", [part(K, "120", "default", ["其余"])], [unanswered]),
            ("239FD", "LB1板厚150,其余h=120", [part(K, "120", "default", ["其余"])], [unanswered]),
            ("239FD", "板面标高7.750m,卫生间板面标高7.700m", [part(E, "7.700", "room", ["卫生间"])], [unanswered]),
            ("239FD", "地下室顶板厚180", [part(K, "180", "room", ["地下室"])], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "屋面h=120", [part(K, "120")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "屋顶h=150", [part(K, "150", "room", ["屋顶"])], [(d, at.SCOPE_NOT_PLACE)]),
            ("25A49", "1-2轴楼梯板厚120", [part(K, "120", "axis_range", [], "1", "2")], [(d, at.SCOPE_NOT_PAIRED)]),
            # what may stay unsaid
            ("239FD", "A-C轴范围内板厚150", [part(K, "150", "axis_range", ["A-C轴"], "A", "C")], [ok]),
            ("239FD", "1-2轴范围内板面标高7.700", [part(E, "7.700", "axis_range", ["1-2轴"], "1", "2")], [ok]),
            ("239FD", "现浇板厚度均为120", [part(K, "120")], [ok]),
            ("239FD", "板厚度h=120", [part(K, "120")], [ok]),
            ("239FD", "未注明的现浇楼板厚度均为120mm", [part(K, "120")], [ok]),
            ("239FD", "板厚(mm):120", [part(K, "120")], [ok]),
            ("239FD", "其余板面标高7.750m", [part(E, "7.750", "default", ["其余"])], [ok]),
            ("239FD", "楼板面标高均为7.750", [part(E, "7.750")], [ok]),
            ("239FD", "现浇板顶标高均为7.750", [part(E, "7.750")], [ok]),
            ("239FD", "本层楼板板面标高为7.750", [part(E, "7.750")], [ok]),
            ("239FD", "其余板面建筑标高7.750", [part(E, "7.750", "default", ["其余"])], [ok]),
            ("239FD", "现浇板混凝土C30,板厚均为120", [part(K, "120")], [ok]),
            ("239FD", "混凝土强度等级C30,未注明板厚为120", [part(K, "120")], [ok]),
            ("239FD", "板面标高为7.750,混凝土C30", [part(E, "7.750")], [ok]),
            ("239FD", "C30混凝土板面标高7.750", [part(E, "7.750")], [ok]),
            ("239FD", "现浇板厚度均为120(未注明处)", [part(K, "120")], [ok]),
            ("239FD", "其他板面标高7.750", [part(E, "7.750", "default", ["其他"])], [ok]),
            ("239FD", "其它板面标高7.750", [part(E, "7.750", "default", ["其它"])], [ok]),
            ("239FD", "门厅以外板厚120", [part(K, "120")], [ok]),
            ("239FD", "阳台以外板厚120", [part(K, "120")], [ok]),
            ("239FD", "楼梯除外,板厚均为120", [part(K, "120")], [ok]),
            ("239FD", "走道除外,板面标高均为7.750", [part(E, "7.750")], [ok]),
            ("239FD", "雨篷除外,板厚均为120", [part(K, "120")], [ok]),
            ("239FD", "除卫生间外,板面结构标高均为7.750", [part(E, "7.750")], [ok]),
            ("239FD", "卫生间(不含前室)板面标高7.700", [part(E, "7.700", "room", ["卫生间"])], [ok]),
            ("239FD", "卫生间降板,板面标高H-0.050", [part(E, "H-0.050", "room", ["卫生间"])], [ok]),
            ("239FD", "A1区板面标高7.700", [part(E, "7.700", "room", ["A1区"])], [ok]),
            ("239FD", "板厚:1-2轴150", [part(K, "150", "axis_range", [], "1", "2")], [ok]),
            ("239FD", "板面标高7.750m,卫生间板面标高7.700m", [part(E, "7.750"), part(E, "7.700", "room", ["卫生间"])], [ok, ok]),
            ("239FD", "1轴至3轴之间板厚150", [part(K, "150", "axis_range", [], "1", "3")], [ok]),
            ("239FD", "1-2轴之间范围内的板厚=150", [part(K, "150", "axis_range", [], "1", "2")], [ok]),
            ("239FD", "本图范围内板厚=120", [part(K, "120")], [ok]),
            ("239FD", "本层范围内板面标高均为7.750", [part(E, "7.750")], [ok]),
            ("239FD", "全图范围板厚120", [part(K, "120")], [ok]),
            ("24781", "屋面板厚=120", [part(K, "120")], [ok]),
            ("239FD", "卫生间/厨房板面标高7.700", [part(E, "7.700", "room", ["卫生间", "厨房"])], [ok]),
            ("239FD", "板厚(120)", [part(K, "120")], [ok]),
            ("239FD", "板厚【120】", [part(K, "120")], [ok]),
            ("239FD", "C30/C35混凝土,板厚120", [part(K, "120")], [ok]),
            ("239FD", "板面标高均为+7.750", [part(E, "+7.750")], [ok]),
            ("239FD", "图示卫生间板面标高7.700", [part(E, "7.700", "room", ["卫生间"])], [ok]),
            ("239FD", "卫生间范围内h=120", [part(K, "120", "room", ["卫生间"])], [ok]),
            ("239FD", "1-2轴范围板厚150", [part(K, "150", "axis_range", [], "1", "2")], [ok]),
        ]
        self._table(cases)

    def test_words_after_the_value_s_piece_are_remarks_or_abstain(self):
        """The pieces without a number after the value's may hold a note's remarks (详见结施,
        做法见图集, 钢筋双层双向, 梁顶与板顶平齐), for a default 除注明外 / 未注明者, and what
        the whitelist explains; anything more (用于卫生间, 局部, LB1, (+)) makes the value
        abstain: it may be said of a place the answer does not name. A condition there drops.
        A remark is whole: a pointer to a figure (如图所示, 详见图示) may point at a marked area,
        and 板底 / 附加板 / 屋面 name another face, slab or level; 配筋如图所示 and 楼面做法见建施
        stay remarks (the latter no base either)."""

        d, a, ok = "dropped", "abstained", ("accepted", None)
        K, E = "slab_thickness", "top_elevation"
        after = [(a, at.WORDS_AFTER_VALUE)]
        cases = [
            ("239FD", "板厚=150,如图所示", [part(K, "150")], after),
            ("239FD", "板厚=150,详见图示", [part(K, "150")], after),
            ("239FD", "板厚=150,见图示", [part(K, "150")], after),
            ("239FD", "板厚=150,图中所示", [part(K, "150")], after),
            ("239FD", "板厚=150,所示", [part(K, "150")], after),
            ("239FD", "板厚=150,详见所示", [part(K, "150")], after),
            ("239FD", "板厚=150,见图", [part(K, "150")], after),
            ("239FD", "板厚=150,附加板", [part(K, "150")], after),
            ("239FD", "板厚=150,屋面板底", [part(K, "150")], after),
            ("24781", "板厚=150,屋面板底", [part(K, "150")], after),
            ("24781", "板厚=150,板底", [part(K, "150")], after),
            ("239FD", "板厚=120,屋面", [part(K, "120")], after),
            ("24781", "板厚=120,楼面", [part(K, "120")], after),
            ("24781", "板厚=120,屋面", [part(K, "120")], [ok]),
            ("239FD", "板厚=120,配筋如图所示", [part(K, "120")], [ok]),
            ("239FD", "板厚=120,附加筋见大样", [part(K, "120")], [ok]),
            ("239FD", "板厚=120,板面附加钢筋见图", [part(K, "120")], [ok]),
            ("239FD", "板面标高7.750,楼面做法见建施", [part(E, "7.750")], [ok]),
            ("239FD", "板面标高7.750,建筑做法见建施", [part(E, "7.750")], [ok]),
            ("239FD", "板面标高7.750,地面做法见建施", [part(E, "7.750")], [ok]),
            ("239FD", "卫生间板面标高7.700,楼面做法见建施", [part(E, "7.700", "room", ["卫生间"])], [ok]),
            ("239FD", "板面标高7.750,屋面防水做法见建施", [part(E, "7.750")], after),
            ("239FD", "板厚=150,用于卫生间", [part(K, "150")], after),
            ("239FD", "板厚=150,用于卫生间", [part(K, "150", "room", ["卫生间"])], [(d, at.SCOPE_NOT_PAIRED)]),
            ("239FD", "板面标高=7.700,见卫生间详图", [part(E, "7.700")], after),
            ("239FD", "板厚=150,(卫生间)", [part(K, "150")], after),
            ("239FD", "板厚=150,LB1", [part(K, "150")], after),
            ("239FD", "板厚=150,(+)", [part(K, "150")], after),
            ("239FD", "板厚=150,图示范围", [part(K, "150")], after),
            ("239FD", "现浇板h=150,仅用于1-2轴范围,卫生间板面标高H-0.050", [part(K, "150")], after),
            ("239FD", "卫生间板面标高7.700,除注明外", [part(E, "7.700", "room", ["卫生间"])], after),
            ("239FD", "1-2轴板厚150,卫生间", [part(K, "150", "axis_range", [], "1", "2")], after),
            ("239FD", "板厚150,跨度大于4.5m时", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "板厚=120,梁顶与板顶平齐", [part(K, "120")], [ok]),
            ("239FD", "板厚=120,详见结构总说明", [part(K, "120")], [ok]),
            ("239FD", "h=120,做法见图集", [part(K, "120")], [ok]),
            ("239FD", "板面标高=7.750,板底钢筋见图", [part(E, "7.750")], [ok]),
            ("239FD", "板厚=120,未注明配筋见总说明", [part(K, "120")], [ok]),
            ("239FD", "板厚=120,双层双向配筋", [part(K, "120")], [ok]),
            ("239FD", "板厚=120,预埋件见详图", [part(K, "120")], [ok]),
            ("239FD", "板厚=120,施工时注意预留洞口", [part(K, "120")], [ok]),
            ("239FD", "板厚=120,楼板钢筋锚入梁内", [part(K, "120")], [ok]),
            ("239FD", "板厚=120,附加钢筋见大样", [part(K, "120")], [ok]),
            ("239FD", "板厚=120,配筋见平面图所示", [part(K, "120")], [ok]),
            ("239FD", "板厚=120,详见建施", [part(K, "120")], [ok]),
            ("239FD", "板厚=120,图中未注明者", [part(K, "120")], [ok]),
            ("239FD", "板厚=120,除注明外", [part(K, "120")], [ok]),
            ("239FD", "卫生间板面标高H-0.050,卫生间降板", [part(E, "H-0.050", "room", ["卫生间"])], [ok]),
            ("239FD", "卫生间板面标高H-0.050,详见建施", [part(E, "H-0.050", "room", ["卫生间"])], [ok]),
            ("24781", "屋面板面标高=22.500,结构找坡", [part(E, "22.500")], [ok]),
            ("239FD", "A-C轴板厚150,A-C轴范围内", [part(K, "150", "axis_range", [], "A", "C")], [ok]),
        ]
        self._table(cases)

    def _titled(self, title: str, text: str, parts: list[dict]) -> list[tuple[str, str | None]]:
        """239FD's plan under another title."""

        [view] = slab_views("239FD")
        titled = dataclasses.replace(view, title=dataclasses.replace(view.title, text=title, raw=title))
        clause = at.NoteClauseInput(text=text, handles=("FFFF1",), view_key=view.key, origin="evaluation")
        job = at.build_note_clause_task([titled], clauses=[clause], thinking=at.THINKING)
        outcome = run(job, scripted(a2_answer({"c1": parts})))
        return [(str(item.state), item.drop_reason) for item in outcome.items if item.item_id.startswith("c1")]

    def test_roof_and_floor_follow_the_view_title(self):
        """A default's 楼面 is another level on a roof's plan, its 屋面 on any other (a storey's,
        or 239FD's 标高7.750m处…, which names no roof); 顶板 is the floor's own only on a roof's
        plan or one naming 顶板 (地下室顶板…)."""

        d, ok = "dropped", ("accepted", None)
        K = "slab_thickness"
        cases = [
            ("二层现浇板配筋图", "屋面板厚=150", [(d, at.SCOPE_NOT_DEFAULT)]),
            ("二层现浇板配筋图", "楼面板厚=120", [ok]),
            ("三层楼面现浇板配筋图", "屋面板厚=150", [(d, at.SCOPE_NOT_DEFAULT)]),
            ("楼面现浇板配筋图", "屋面板厚=150", [(d, at.SCOPE_NOT_DEFAULT)]),
            ("屋面层现浇板配筋图", "屋面板厚=120", [ok]),
            ("屋面层现浇板配筋图", "楼面板厚=120", [(d, at.SCOPE_NOT_DEFAULT)]),
            ("电梯机房屋顶现浇板配筋图", "楼面板厚=120", [(d, at.SCOPE_NOT_DEFAULT)]),
            ("电梯机房屋顶现浇板配筋图", "屋面板厚=120", [ok]),
            ("标高7.750m处现浇板配筋图", "屋面板厚=120", [(d, at.SCOPE_NOT_DEFAULT)]),
            ("标高7.750m处现浇板配筋图", "楼面板厚=120", [ok]),
            ("标高7.750m处现浇板配筋图", "顶板厚=120", [(d, at.SCOPE_NOT_DEFAULT)]),
            ("二层现浇板配筋图", "顶板厚=120", [(d, at.SCOPE_NOT_DEFAULT)]),
            ("地下室顶板配筋图", "顶板厚=120", [ok]),
            ("地下室顶板配筋图", "屋面板厚=120", [(d, at.SCOPE_NOT_DEFAULT)]),
            ("屋面层现浇板配筋图", "顶板厚=120", [ok]),
            ("电梯机房屋顶现浇板配筋图", "顶板厚=120", [ok]),
        ]
        for title, text, expected in cases:
            with self.subTest(title=title, text=text):
                self.assertEqual(self._titled(title, text, [part(K, text[-3:])]), expected)

    def test_a_member_the_title_names_is_still_a_member(self):
        """A title may name the member ("…现浇板及雨篷板配筋图"). The axis or room wording then
        repeats the title, and only the member word before 板 keeps the member's thickness off
        the range's or the room's slabs. Title words are whole runs of two or more characters
        of it: 高处 is no word of 标高7.750m处…, 梯 none of 楼梯、电梯机房屋面…."""

        d, ok = "dropped", ("accepted", None)
        K, E = "slab_thickness", "top_elevation"
        for word in ("楼梯", "梯段", "悬挑", "外挑", "雨篷", "空调", "阳台", "平台", "降", "预制", "叠合", "空心", "屋面", "楼面", "挑檐"):
            title = f"标高7.750m处现浇板及{word}板配筋图"
            with self.subTest(word=word):
                self.assertEqual(self._titled(title, f"1-2轴{word}板厚100", [part(K, "100", "axis_range", [], "1", "2")]),
                                 [(d, at.SCOPE_NOT_PAIRED)])
                self.assertEqual(self._titled(title, f"卫生间{word}板厚100", [part(K, "100", "room", ["卫生间"])]), [(d, at.SCOPE_NOT_PAIRED)])
        self.assertEqual(self._titled("标高7.750m处现浇板及雨篷板配筋图", "1-2轴板厚100", [part(K, "100", "axis_range", [], "1", "2")]), [ok])
        self.assertEqual(self._titled("标高7.750m处现浇板及雨篷板配筋图", "1-2轴板厚100,雨篷板", [part(K, "100", "axis_range", [], "1", "2")]),
                         [("abstained", at.WORDS_AFTER_VALUE)])
        self.assertEqual(self._titled("标高7.750m处现浇板配筋图", "1-2轴高处板面标高8.350", [part(E, "8.350", "axis_range", [], "1", "2")]),
                         [(d, at.SCOPE_NOT_PAIRED)])
        self.assertEqual(self._titled("楼梯、电梯机房屋面现浇板配筋图", "1-2轴梯板厚120", [part(K, "120", "axis_range", [], "1", "2")]),
                         [(d, at.SCOPE_NOT_PAIRED)])
        self.assertEqual(self._titled("楼梯、电梯机房屋面现浇板配筋图", "1-2轴楼梯电梯板面标高7.700",
                                      [part(E, "7.700", "axis_range", [], "1", "2")]), [ok])

    def test_a_bracket_after_the_value_is_the_next_value_s_only_when_alike(self):
        """A bracket right after the value (its unit allowed) gives way to the next number when
        that number is of the same kind and the bracket holds no base; otherwise the bracket is
        the value's own: what it says must be explained, and a member or mark in it abstains.
        The next value's number must then be answered too; written bare in the bracket, it has
        no quantity word, so the clause is held back whole."""

        d, a, ok = "dropped", "abstained", ("accepted", None)
        K, E = "slab_thickness", "top_elevation"
        unanswered = (a, at.NUMBER_UNANSWERED)
        toilet = part(E, "7.700", "room", ["卫生间"])
        cases = [
            ("239FD", "板面标高7.750 (卫生间7.700)", [part(E, "7.750")], [unanswered]),
            ("239FD", "板面标高7.750 (卫生间7.700)", [part(E, "7.750"), toilet], [unanswered, (d, at.QUANTITY_WORD_MISSING)]),
            ("239FD", "板面标高7.750(卫生间7.700(含前室))", [part(E, "7.750")], [unanswered]),
            ("239FD", "板面标高7.750(卫生间7.700(含前室))", [part(E, "7.750"), toilet], [unanswered, (d, at.QUANTITY_WORD_MISSING)]),
            ("239FD", "板厚120(跨度大于4.5m时150)", [part(K, "120")], [unanswered]),
            ("239FD", "板厚120(跨度大于4.5m时150)", [part(K, "150")], [(d, at.QUANTITY_WORD_MISSING)]),
            ("239FD", "板面标高7.750(卫生间板面标高7.700)", [toilet], [unanswered]),
            ("239FD", "板面标高7.750(卫生间板面标高7.700)", [part(E, "7.750"), toilet], [ok, ok]),
            ("239FD", "板厚120(跨度4200以内)", [part(K, "120")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "板厚120卫生间(100)", [part(K, "120")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "板面标高7.750本层(卫生间7.700)", [part(E, "7.750")], [(d, at.RELATIVE_WITHOUT_BASE)]),
            ("239FD", "板面标高7.750楼面(卫生间7.700)", [part(E, "7.750")], [(d, at.RELATIVE_WITHOUT_BASE)]),
            ("42685", "卫生间板面标高-0.050(本层楼面为±0.000)", [part(E, "-0.050", "room", ["卫生间"])], [(d, at.RELATIVE_WITHOUT_BASE)]),
            ("239FD", "卫生间板面标高7.700(KL3顶)", [part(E, "7.700", "room", ["卫生间"])], [(a, at.MEMBER_IN_BRACKET)]),
            ("239FD", "卫生间标高7.700(梁顶)", [part(E, "7.700", "room", ["卫生间"])], [(a, at.MEMBER_IN_BRACKET)]),
            ("239FD", "卫生间板面标高7.700(墙顶)", [part(E, "7.700", "room", ["卫生间"])], [(a, at.MEMBER_IN_BRACKET)]),
            ("239FD", "卫生间板面标高7.700(LB1)", [part(E, "7.700", "room", ["卫生间"])], [(a, at.MEMBER_IN_BRACKET)]),
            ("239FD", "现浇板厚120(KL1)", [part(K, "120")], [(a, at.MEMBER_IN_BRACKET)]),
            ("239FD", "卫生间板面标高7.700(KL3);卫生间板面标高7.700", [part(E, "7.700", "room", ["卫生间"])], [ok]),
        ]
        self._table(cases)

    def test_two_values_of_a_kind_naming_no_place_are_no_default(self):
        """On a roof's plan 屋面板 is the floor's own slab, so two thicknesses are two defaults;
        on a storey's 屋面 is another level, and the other value is left unanswered."""

        d, a, ok = "dropped", "abstained", ("accepted", None)
        K, E = "slab_thickness", "top_elevation"
        unanswered = (a, at.NUMBER_UNANSWERED)
        cases = [
            ("24781", "现浇板h=120,屋面板h=150", [part(K, "150")], [(a, at.SEVERAL_DEFAULTS)]),
            ("24781", "现浇板h=120,屋面板h=150", [part(K, "120")], [(a, at.SEVERAL_DEFAULTS)]),
            ("239FD", "现浇板h=120,屋面板h=150", [part(K, "150")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "现浇板h=120,屋面板h=150", [part(K, "120")], [unanswered]),
            ("239FD", "楼面板面标高7.750,屋面板面标高7.800", [part(E, "7.800")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "板面结构标高7.750,建筑标高7.800", [part(E, "7.750")], [(a, at.SEVERAL_DEFAULTS)]),
            ("239FD", "板厚120,楼板厚度120", [part(K, "120")], [ok]),
            ("239FD", "悬挑板h=150,其余h=120", [part(K, "120", "default", ["其余"])], [unanswered]),
        ]
        self._table(cases)

    def test_a_value_on_another_base_is_relative(self):
        """Before the value: a difference word or a second base; after it in its piece (or in a
        next piece glossing it — 即 / 比 / 相对 / 低于 … — or holding no number but ±0.000): a
        base (楼面, 本层, 建筑, ±0.000) or 以下 / 以…计 / 以…为准 / 高出 / 差 / 下调; a next
        piece of remarks only (楼面做法见建施) glosses nothing. 42685 is drawn at -0.050 and
        24781's title names no elevation, so none of these is held back as far from it."""

        d, ok = "dropped", ("accepted", None)
        E = "top_elevation"
        rel = [(d, at.RELATIVE_WITHOUT_BASE)]
        room = ["卫生间"]
        cases = [
            ("42685", "卫生间板面标高-0.050,即降板50", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高-0.050,比楼面低50", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高=-0.050,相对本层楼面", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高=-0.050,低于楼面50", [part(E, "-0.050", "room", room)], rel),
            ("24781", "卫生间板面标高=-0.050,以本层楼面为准", [part(E, "-0.050", "room", room)], rel),
            ("24781", "卫生间板面标高=-0.050,本层楼面为±0.000", [part(E, "-0.050", "room", room)], rel),
            ("24781", "卫生间板面标高=-0.050,指相对本层", [part(E, "-0.050", "room", room)], rel),
            ("24781", "电梯机房板面标高=0.300,高出屋面", [part(E, "0.300", "room", ["电梯机房"])], rel),
            ("24781", "卫生间板面标高=-0.050,以室内地坪为准", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高-0.050(以本层楼面计)", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高-0.050(楼面以下)", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高-0.050(室内以下)", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高-0.050(以室内计)", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高-0.050(下调)", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高-0.050(标高差)", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高-0.050(室内地坪以上)", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高同建筑面层:-0.050", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高-0.050建筑", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高下调0.050", [part(E, "0.050", "room", room)], rel),
            ("42685", "卫生间板面与楼面标高差为0.050", [part(E, "0.050", "room", room)], rel),
            ("42685", "板面标高:卫生间为建筑标高-0.050", [part(E, "-0.050", "room", room)], rel),
            ("42685", "标高:卫生间为本层标高-0.050", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面比楼面0.050", [part(E, "0.050", "room", room)], rel),
            ("42685", "卫生间板面标高为本层-0.050", [part(E, "-0.050", "room", room)], [(d, "value_not_verbatim")]),
            ("42685", "卫生间板面标高=楼面结构标高-0.050", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高为本层楼面建筑标高-0.050", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高-0.050,以建筑做法为准", [part(E, "-0.050", "room", room)], rel),
            ("42685", "卫生间板面标高-0.050,楼面做法见建施", [part(E, "-0.050", "room", room)], [ok]),
            ("42685", "卫生间板面标高-0.050,其余板面标高-0.100",
             [part(E, "-0.050", "room", room), part(E, "-0.100", "default", ["其余"])], [ok, ok]),
        ]
        self._table(cases)

    def test_an_elevation_far_from_the_view_title_abstains(self):
        """239FD is drawn at 7.750: an absolute elevation more than 1.5 m from it is not this
        floor's slab whatever the words; a relative one, or a drawing whose title names no
        elevation, is not judged so. (屋面 there is another level before any distance.)"""

        d, a, ok = "dropped", "abstained", ("accepted", None)
        E = "top_elevation"
        far = [(a, at.FAR_FROM_VIEW_ELEVATION)]
        cases = [
            ("239FD", "其余板面标高22.450", [part(E, "22.450")], far),
            ("239FD", "其余板面标高9.250", [part(E, "9.250")], [ok]),
            ("239FD", "其余板面标高9.300", [part(E, "9.300")], far),
            ("239FD", "其余板面标高6.250", [part(E, "6.250")], [ok]),
            ("239FD", "其余板面标高6.200", [part(E, "6.200")], far),
            ("239FD", "屋面标高见22.500-23.000", [part(E, "22.500-23.000")], [(d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "板面标高见22.500-23.000", [part(E, "22.500-23.000")], far),
            ("239FD", "板面标高见9.300-9.500", [part(E, "9.300-9.500")], far),
            ("239FD", "板面标高见6.000-9.500", [part(E, "6.000-9.500")], [ok]),
            ("239FD", "电梯机房板面结构标高22.450", [part(E, "22.450", "room", ["电梯机房"])], far),
            ("239FD", "卫生间板面标高为H-0.050", [part(E, "H-0.050", "room", ["卫生间"])], [ok]),
            ("24781", "其余板面标高-0.050", [part(E, "-0.050")], [ok]),
        ]
        self._table(cases)

    def test_what_a_thickness_or_elevation_measures_is_the_slab(self):
        """Before 厚 / ``h=`` only the slab (…板), the floor's words or a place may stand: a
        layer is another member. Before 标高 a member word, a member's mark (not C30, nor a
        slab's LB1) or a top that is not the slab's makes another member's value."""

        d, ok = "dropped", ("accepted", None)
        K, E = "slab_thickness", "top_elevation"
        member = [(d, at.OTHER_MEMBER_VALUE)]
        cases = [
            ("239FD", "卫生间回填层厚300,板面标高H-0.300", [part(K, "300", "room", ["卫生间"])], member),
            ("239FD", "屋面保温层厚80,板面标高H-0.050", [part(K, "80", "room", ["屋面"])], member),
            ("239FD", "卫生间防水层厚20,板面标高H-0.050", [part(K, "20", "room", ["卫生间"])], member),
            ("239FD", "楼板厚:保温层80", [part(K, "80")], member),
            ("239FD", "1-2轴h=150", [part(K, "150", "axis_range", ["1-2轴"], "1", "2")], [ok]),
            ("239FD", "电梯机房h=150", [part(K, "150", "room", ["电梯机房"])], [ok]),
            ("239FD", "1-2轴KL3顶标高7.700", [part(E, "7.700", "axis_range", ["1-2轴"], "1", "2")], member),
            ("239FD", "1-2轴KL3标高7.700", [part(E, "7.700", "axis_range", ["1-2轴"], "1", "2")], member),
            ("239FD", "1-2轴梁(KL3)顶标高7.700", [part(E, "7.700", "axis_range", ["1-2轴"], "1", "2")], member),
            ("239FD", "卫生间KZ1顶标高7.700", [part(E, "7.700", "room", ["卫生间"])], member),
            ("239FD", "1-2轴WKL2顶标高7.700", [part(E, "7.700", "axis_range", ["1-2轴"], "1", "2")], member),
            ("239FD", "卫生间反坎顶标高7.900", [part(E, "7.900", "room", ["卫生间"])], member),
            ("239FD", "垫层标高7.650", [part(E, "7.650")], member),
            ("239FD", "梁 顶标高7.700,板面标高7.750", [part(E, "7.700")], member),
            ("239FD", "1-2轴KL3梁顶标高7.700", [part(E, "7.700", "axis_range", ["1-2轴"], "1", "2")], [(d, at.BEAM_TOP_ELEVATION)]),
            ("239FD", "梁面标高:卫生间7.700,其余7.750", [part(E, "7.750", "default", ["其余"])], member),
            ("239FD", "LB1板面标高7.700", [part(E, "7.700")], [(d, at.SCOPE_NOT_DEFAULT)]),
        ]
        self._table(cases)

    def test_a_room_is_found_by_its_exact_label(self):
        """239FD labels 电梯井 on the plan: 电梯井 is found, 电梯 (a part of it) is not."""

        [item] = self._synthetic("239FD", "电梯井板面标高7.700", [part("top_elevation", "7.700", "room", ["电梯井"])])
        self.assertEqual((item.payload["binding"], item.payload["labels_found"]), ("scope_labels_found", ["电梯井"]))
        self.assertTrue(set(item.evidence_refs) - {"cad:239FD:FFFF1"})
        [item] = self._synthetic("239FD", "电梯板面标高7.700", [part("top_elevation", "7.700", "room", ["电梯"])])
        self.assertEqual((item.payload["binding"], item.payload["labels_missing"]), ("scope_unlocated", ["电梯"]))

    def test_axis_must_be_on_the_drawing(self):
        [item] = self._synthetic("25D9A", "1-2轴板面结构标高26.200", [part("top_elevation", "26.200", "axis_range", [], "1", "2")])
        self.assertEqual((str(item.state), item.drop_reason), ("dropped", at.AXIS_NOT_ON_DRAWING))
        [item] = self._synthetic("25D9A", "1-2轴楼梯间板面结构标高26.200", [part("top_elevation", "26.200", "axis_range", ["1-2轴楼梯间"], "1", "2")])
        self.assertEqual((str(item.state), item.drop_reason), ("dropped", at.SCOPE_NOT_PAIRED))
        [item] = self._synthetic("25A49", "9-A轴板面结构标高28.250", [part("top_elevation", "28.250", "axis_range", ["9-A轴"], "9", "A")])
        self.assertEqual((str(item.state), item.drop_reason), ("dropped", "axis_not_in_evidence"))

    def test_every_number_of_the_clause_is_answered(self):
        """A number of the clause no accepted part holds may qualify the parts that are
        accepted from outside their pieces ("卫生间降板50", "跨度大于4.5m时150"): the answer
        that leaves it out would set the value where the note does not, so every part abstains.
        WP-C's withdrawn clauses answered the way that once passed, then whole answers; a
        number repeated is held where each part passes, and marks, axes and C30 are words."""

        d, a, ok = "dropped", "abstained", ("accepted", None)
        K, E = "slab_thickness", "top_elevation"
        unanswered = (a, at.NUMBER_UNANSWERED)
        cases = [
            ("239FD", "结构标高:7.750,卫生间降板50", [part(E, "7.750")], [unanswered]),
            ("239FD", "结构标高:7.750;卫生间降板50;未注明板厚均为120", [part(E, "7.750"), part(K, "120")], [unanswered, unanswered]),
            ("239FD", "现浇板厚均为120;跨度大于4.5m时150", [part(K, "120")], [unanswered]),
            ("239FD", "现浇板厚均为120,跨度大于4.5m时150", [part(K, "120")], [unanswered]),
            ("239FD", "未注明板厚均为120,跨度大于4.5m的板150", [part(K, "120")], [unanswered]),
            ("239FD", "现浇板厚均为120,跨度大于4.5m的板厚150", [part(K, "120"), part(K, "150")], [unanswered, (d, at.SCOPE_NOT_DEFAULT)]),
            ("239FD", "结构标高:7.750,卫生间降板50", [part(E, "7.750"), part(E, "50", "room", ["卫生间"])],
             [unanswered, (d, "value_pattern_mismatch")]),
            ("239FD", "卫生间板面标高7.700,其余板面结构标高7.750",
             [part(E, "7.700", "room", ["卫生间"]), part(E, "7.750", "default", ["其余"])], [ok, ok]),
            ("239FD", "卫生间板面标高7.700,其余板面结构标高7.750", [part(E, "7.750", "default", ["其余"])], [unanswered]),
            ("239FD", "板厚120,楼板厚度120", [part(K, "120")], [ok]),
            ("239FD", "卫生间板面标高7.700;卫生间板面标高7.700", [part(E, "7.700", "room", ["卫生间"])], [ok]),
            ("239FD", "现浇板混凝土C30,板厚均为120", [part(K, "120")], [ok]),
            ("239FD", "卫生间(含LB1)板面标高7.700", [part(E, "7.700", "room", ["卫生间"])], [ok]),
            ("25A49", "1-2轴板面标高26.200", [part(E, "26.200", "axis_range", [], "1", "2")], [ok]),
        ]
        self._table(cases)

    def test_a_room_scope_is_a_place(self):
        """A room part names a place: not a level or a heading (结构标高, 屋顶), a default's
        wording (其余…, 未注明的, 除…外), an axis, a mark, a member or a condition, but a name
        ending like a room or a zone. Being a text of the plan is no place: 板面通长筋 is one
        on 239FD."""

        d, ok = "dropped", ("accepted", None)
        K, E = "slab_thickness", "top_elevation"
        not_place = [(d, at.SCOPE_NOT_PLACE)]
        cases = [
            ("239FD", "结构标高:卫生间:7.700", [part(E, "7.700", "room", ["结构标高"])], not_place),
            ("239FD", "屋顶h=150", [part(K, "150", "room", ["屋顶"])], not_place),
            ("239FD", "其余现浇板面结构标高7.750", [part(E, "7.750", "room", ["其余现浇板面结构标高"])], not_place),
            ("239FD", "平面图中未特殊注明的现浇板厚均为140", [part(K, "140", "room", ["平面图中未特殊注明的"])], not_place),
            ("239FD", "除卫生间外板面标高7.750", [part(E, "7.750", "room", ["除卫生间外"])], not_place),
            ("239FD", "1-2轴卫生间板面标高7.700", [part(E, "7.700", "room", ["1-2轴卫生间"])], not_place),
            ("239FD", "LB1板厚150", [part(K, "150", "room", ["LB1"])], not_place),
            ("239FD", "卫生间悬挑板厚100", [part(K, "100", "room", ["卫生间悬挑板"])], not_place),
            ("239FD", "电梯井悬挑板厚100", [part(K, "100", "room", ["电梯井", "悬挑板"])], not_place),
            ("239FD", "跨度大于4.5m的卫生间板厚150", [part(K, "150", "room", ["跨度大于4.5m的卫生间"])], not_place),
            ("239FD", "仅卫生间板面标高7.700", [part(E, "7.700", "room", ["仅卫生间"])], not_place),
            ("239FD", "局部卫生间板面标高7.700", [part(E, "7.700", "room", ["局部卫生间"])], not_place),
            ("239FD", "电梯井板面标高7.700", [part(E, "7.700", "room", ["电梯井"])], [ok]),
            ("239FD", "卫生间处板面标高7.700", [part(E, "7.700", "room", ["卫生间处"])], [ok]),
            ("239FD", "A1区板面标高7.700", [part(E, "7.700", "room", ["A1区"])], [ok]),
            ("239FD", "设备区板面标高7.700", [part(E, "7.700", "room", ["设备区"])], [ok]),
            ("239FD", "电梯机房h=150", [part(K, "150", "room", ["电梯机房"])], [ok]),
            ("239FD", "主楼h=180", [part(K, "180", "room", ["主楼"])], [ok]),
        ]
        # the slab reader's qualified names before a room: none joins 厨房 as a place
        # (升高 / 抬高 / 低于 / 高于 / 较 make an elevation relative before; a thickness has no base)
        relative = ("升高房间", "抬高房间", "低于楼面卫生间", "高于楼面卫生间", "荷载较大房间")
        for name in relative:
            cases.append(("239FD", f"{name},厨房板厚100", [part(K, "100", "room", [name, "厨房"])], not_place))
        for name in ("次梁间", "柱间", "隔墙间", "悬挑房间", "大跨度房间", "升高房间", "抬高房间", "低于楼面卫生间", "高于楼面卫生间", "相对卫生间",
                     "局部房间", "部分房间", "个别房间", "范围内房间", "两轴之间房间", "两楼梯之间房间", "图示房间", "阴影房间", "填充房间",
                     "三层以上房间", "三层以下房间", "面积大于房间", "面积小于房间", "面积超过房间", "短边≥4.2m房间", "仅卫生间", "用于卫生间",
                     "适用房间", "荷载较大房间", "荷载大的房间", "其余房间", "除卫生间外房间", "KL3所在房间", "板面通长筋"):
            expected = [(d, at.RELATIVE_WITHOUT_BASE)] if name in relative else not_place
            cases.append(("239FD", f"{name},厨房板面标高7.700", [part(E, "7.700", "room", [name, "厨房"])], expected))
        self._table(cases)

    def test_a_piece_the_reader_did_not_understand_is_answered(self):
        """Production input names the pieces the reader did not understand: each must hold an
        accepted part's value, room or axis range, or be only remarks. A part held in a piece
        the reader found far from the view's level abstains, and so does every part when such
        a piece is not in the text."""

        a, ok = "abstained", ("accepted", None)
        K, E = "slab_thickness", "top_elevation"
        unexplained = [(a, at.READER_PIECE_UNANSWERED)]
        far = [(a, at.FAR_FROM_VIEW_ELEVATION)]
        room = part(E, "7.700", "room", ["卫生间"])
        cases = [
            ("现浇板厚均为120", ("现浇板厚均为120",), None, [part(K, "120")], [ok]),
            ("卫生间板面标高7.700,详见建施", ("详见建施",), None, [room], [ok]),
            ("卫生间板面标高7.700,建筑找坡", ("建筑找坡",), None, [room], unexplained),
            ("卫生间处,板面标高7.700", ("卫生间处",), None, [part(E, "7.700", "room", ["卫生间处"])], [ok]),
            ("1-2轴范围内,板面标高7.700", ("1-2轴范围内",), None, [part(E, "7.700", "axis_range", [], "1", "2")], [ok]),
            ("1-2轴范围内,板面标高7.700", ("1-3轴范围内",), None, [part(E, "7.700", "axis_range", [], "1", "2")], unexplained),
            ("其余板面标高7.750", ("其余板面标高7.750",), at.UNPARSED_FAR_FROM_LEVEL, [part(E, "7.750", "default", ["其余"])], far),
            ("其余板面标高7.750", ("板面标高7.750,",), at.UNPARSED_FAR_FROM_LEVEL, [part(E, "7.750", "default", ["其余"])], far),
            ("卫生间处,板面标高7.700", ("卫生间处",), at.UNPARSED_FAR_FROM_LEVEL, [part(E, "7.700", "room", ["卫生间处"])], [ok]),
        ]
        [view] = slab_views("239FD")
        for text, pieces, reason, parts, expected in cases:
            with self.subTest(text=text, pieces=pieces, reason=reason):
                clause = at.NoteClauseInput(text=text, handles=("FFFF1",), view_key=view.key, reader_reason=reason or "not_fully_explained",
                                            pieces=pieces)
                outcome = run(a2_job("239FD", clauses=[clause]), scripted(a2_answer({"c1": parts})))
                self.assertEqual([(str(item.state), item.drop_reason) for item in outcome.items], expected)


def reader_plan(lines, title=None):
    """The slab reader's synthetic plan (``test_slab_reader``) with these note lines."""

    try:
        from test_slab_reader import PLAN_TITLE, slab_view
    except ImportError:  # this module imported as tests.test_column_slab_assist
        from tests.test_slab_reader import PLAN_TITLE, slab_view
    return slab_view(lines, drawing_id="PIECES", title=title or PLAN_TITLE)[1]


class NoteClauseReaderInputTests(unittest.TestCase):
    """Production input, end to end on the slab reader's synthetic plan: a withdrawn clause
    comes with the pieces the reader did not understand, and an answer is accepted only if it
    explains them too (holds their number, names their place or axes, or they are only
    remarks). A part held where the reader found the elevation far from the view's level
    abstains, though the title alone could not tell."""

    def judge(self, lines, clause, parts, title=None):
        view = reader_plan(lines, title)
        inputs = at.unparsed_note_clauses(read_slab_notes(view))
        self.assertEqual([(item.text, item.reader_reason, item.pieces) for item in inputs], [clause])
        outcome = run(at.build_note_clause_task([view], thinking=at.THINKING), scripted(a2_answer({"c1": parts})))
        return [(str(item.state), item.drop_reason) for item in outcome.items if item.item_id.startswith("c1")]

    def test_withdrawn_clauses_stay_withdrawn(self):
        d, a, ok = "dropped", "abstained", ("accepted", None)
        K, E = "slab_thickness", "top_elevation"
        unanswered = (a, at.NUMBER_UNANSWERED)
        loose, no_rule = "not_fully_explained", "no_rule_matched"
        cases = [
            (("1.结构标高:7.750,卫生间降板50",), ("结构标高:7.750,卫生间降板50", loose, ("卫生间降板50",)), [part(E, "7.750")], [unanswered]),
            (("1.结构标高:7.750;卫生间降板50;未注明板厚均为120",), ("结构标高:7.750;卫生间降板50;未注明板厚均为120", loose, ("卫生间降板50",)),
             [part(E, "7.750"), part(K, "120")], [unanswered, unanswered]),
            (("1.现浇板厚均为120;跨度大于4.5m时150",), ("现浇板厚均为120;跨度大于4.5m时150", loose, ("跨度大于4.5m时150",)),
             [part(K, "120")], [unanswered]),
            (("1.现浇板厚均为120,跨度大于4.5m时150",), ("现浇板厚均为120,跨度大于4.5m时150", loose, ("跨度大于4.5m时150",)),
             [part(K, "120")], [unanswered]),
            (("1.未注明板厚均为120,跨度大于4.5m的板150",), ("未注明板厚均为120,跨度大于4.5m的板150", loose, ("跨度大于4.5m的板150",)),
             [part(K, "120")], [unanswered]),
            (("1.卫生间板面标高7.700,建筑找坡",), ("卫生间板面标高7.700,建筑找坡", loose, ("建筑找坡",)),
             [part(E, "7.700", "room", ["卫生间"])], [(a, at.READER_PIECE_UNANSWERED)]),
            (("1.卫生间板面标高7.700,以建筑图为准",), ("卫生间板面标高7.700,以建筑图为准", loose, ("以建筑图为准",)),
             [part(E, "7.700", "room", ["卫生间"])], [(d, at.RELATIVE_WITHOUT_BASE)]),
            (("1.1-2轴高处板面标高8.350",), ("1-2轴高处板面标高8.350", loose, ("1-2轴高处板面标高8.350",)),
             [part(E, "8.350", "axis_range", [], "1", "2")], [(d, at.SCOPE_NOT_PAIRED)]),
            (("1.结构标高:7.750;平面图中未特殊注明的现浇板厚均为140", "2.卫生间降板50"), ("卫生间降板50", no_rule, ("卫生间降板50",)),
             [part(E, "50", "room", ["卫生间"])], [(d, "value_pattern_mismatch")]),
            (("1.卫生间处,板面标高7.700",), ("卫生间处,板面标高7.700", loose, ("卫生间处",)), [part(E, "7.700", "room", ["卫生间处"])], [ok]),
            (("1.卫生间板面标高为H-0.050",), ("卫生间板面标高为H-0.050", no_rule, ("卫生间板面标高为H-0.050",)),
             [part(E, "H-0.050", "room", ["卫生间"])], [ok]),
        ]
        for lines, clause, parts, expected in cases:
            with self.subTest(lines=lines):
                self.assertEqual(self.judge(lines, clause, parts), expected)

    def test_a_member_the_title_names_stays_withdrawn(self):
        title = "标高7.750m处现浇板及雨篷板配筋图"
        self.assertEqual(self.judge(("1.1-2轴雨篷板厚100",), ("1-2轴雨篷板厚100", "not_fully_explained", ("1-2轴雨篷板厚100",)),
                                    [part("slab_thickness", "100", "axis_range", [], "1", "2")], title), [("dropped", at.SCOPE_NOT_PAIRED)])

    def test_far_from_the_view_level_stays_far(self):
        """主屋面… names no elevation, so A2 alone accepts the toilets at -0.050 on it; the
        reader found the roof at 22.5 m."""

        roof = "主屋面现浇板配筋图"
        lines = ("1.屋面采用结构找坡,屋面标高见22.500-23.000;卫生间板面标高-0.050",)
        clause = ("卫生间板面标高-0.050", "far_from_view_level", ("卫生间板面标高-0.050",))
        toilet = [part("top_elevation", "-0.050", "room", ["卫生间"])]
        self.assertEqual(self.judge(lines, clause, toilet, roof), [("abstained", at.FAR_FROM_VIEW_ELEVATION)])
        view = reader_plan(lines, roof)
        evaluation = at.NoteClauseInput(text=clause[0], handles=("FFFF1",), view_key=view.key, origin="evaluation")
        outcome = run(at.build_note_clause_task([view], clauses=[evaluation], thinking=at.THINKING), scripted(a2_answer({"c1": toilet})))
        self.assertEqual([(str(item.state), item.drop_reason) for item in outcome.items], [("accepted", None)])


@NEEDS_PROJECT
class NoteClauseReplayTests(unittest.TestCase):
    def test_declared_level_answers(self):
        for drawing in A2_RECORDED_AT_DECLARED:
            with self.subTest(drawing):
                outcome = run(a2_job(drawing), replay())
                self.assertEqual(outcome.status, AssistStatus.COMPLETED)
                self.assertEqual(a2_parts(outcome), A2_GOLDEN[drawing])

    def test_off_answers(self):
        for drawing, golden in A2_GOLDEN.items():
            with self.subTest(drawing):
                outcome = run(a2_job(drawing, "off"), replay())
                self.assertEqual(outcome.status, AssistStatus.COMPLETED)
                self.assertEqual(a2_parts(outcome), golden)

    def test_overlay_shape(self):
        job = a2_job("24781")
        outcome = run(job, replay())
        overlay = at.note_clause_overlay(outcome, job.candidates)
        json.dumps(overlay, ensure_ascii=False)
        self.assertEqual((overlay["drawing_id"], overlay["formal_number"]), ("24781", "27/33"))
        first, second = overlay["clauses"]
        self.assertEqual(first["state"], "split")
        self.assertEqual([p["payload"]["value_text"] for p in first["parts"]], ["22.500-23.000", "120"])
        records = {proposal.record_id for proposal in outcome.proposals()}
        self.assertEqual(len(records), 3)
        self.assertTrue(all(p["assist_ref"] in records for clause in overlay["clauses"] for p in clause["parts"]))
        self.assertEqual(second["parts"][0]["payload"]["labels_missing"], ["排烟机房", "电梯机房"])

    def test_provider_unavailable_means_no_assist(self):
        job = a2_job("239FD")
        outcome = run(job, LLMProviderAdapter.deepseek(model=MODEL, available=lambda: False))
        self.assertEqual((outcome.status, outcome.items), (AssistStatus.UNAVAILABLE, ()))
        self.assertEqual({clause["state"] for clause in at.note_clause_overlay(outcome, job.candidates)["clauses"]}, {at.GAP_NOT_RUN})

    def test_missing_sample_fails(self):
        with self.assertRaises(ReplayMiss):
            run(a2_job("239FD", clauses=trigger_clauses("239FD")[:1]), replay_only())


if __name__ == "__main__":
    unittest.main()
