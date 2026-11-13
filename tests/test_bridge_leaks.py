"""Tool calls a model wrote into its answer: telling them from ordinary answers, cutting them out of
what the desktop shows, and the one nudge the session sends before it completes.

Run::
    python -m unittest tests.test_bridge_leaks -v
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cdm_ir.vnext.desktop_bridge import leaks, sessions
from cdm_ir.vnext.desktop_bridge.leaks import LEAK_NOTE, NUDGE_MARK, clean_events, is_nudge, leak_start, strip_leak

FINDINGS = [{
    "title": "基础形式写成条形基础", "category": "drawing_conflict",
    "plan_anchor": {"paragraph_id": "p1", "quote": "基础结构形式 条形基础"},
    "evidence": [{"drawing_id": "01/33", "handles": ["9A"], "note": "采用柱下独立基础"}],
}]
BEFORE = "现在把已确认的问题逐一记入审查问题库。"
DSML = (
    f"{BEFORE}\n\n<｜DSML｜ calls>\n<｜DSML｜ invoke name=\"review_findings_record\">\n"
    "<｜DSML｜ parameter name=\"inbox_entry_id\" string=\"true\">inbox:reference:ab12</｜DSML｜ parameter>\n"
    f"<｜DSML｜ parameter name=\"findings\" string=\"false\">{json.dumps(FINDINGS, ensure_ascii=False)}</｜DSML｜ parameter>\n"
    "</｜DSML｜ invoke>\n</｜DSML｜ calls>"
)
TOOLS = {"review_findings_record", "review.findings.record"}


def known(name: str) -> bool:
    return name in TOOLS


class LeakDetectionTests(unittest.TestCase):
    def test_call_markup_and_argument_blocks(self) -> None:
        arguments = json.dumps({"inbox_entry_id": "inbox:reference:ab12", "findings": FINDINGS}, ensure_ascii=False, indent=2)
        cases = {
            "dsml": (DSML, DSML.index("<｜DSML｜")),
            "tokens": (f"{BEFORE}<｜tool▁calls▁begin｜><｜tool▁call▁begin｜>review_findings_record", len(BEFORE)),
            "tool_call": (f"{BEFORE}\n<tool_call>\n{{\"name\": \"x\"}}", len(BEFORE) + 1),
            "invoke": (f"{BEFORE}\n<invoke name=\"review_findings_record\">", len(BEFORE) + 1),
            "function": (f"{BEFORE}\n<function=review.findings.record>{{}}", len(BEFORE) + 1),
            "functions": (f"{BEFORE}\nfunctions.review_findings_record({{}})", len(BEFORE) + 1),
            "json": (f"{BEFORE}\n\n{arguments}", len(BEFORE) + 2),
            "fenced json": (f"{BEFORE}\n\n```json\n{arguments}\n```", len(BEFORE) + 2),
            "json after text": (f"{BEFORE}参数：{arguments}", len(BEFORE) + 3),
        }
        for name, (text, start) in cases.items():
            with self.subTest(name):
                self.assertEqual(leak_start(text, known), start)
                self.assertEqual(strip_leak(text, known), f"{text[:start].rstrip()}\n\n{LEAK_NOTE}")
        self.assertEqual(strip_leak(DSML[DSML.index("<"):], known), LEAK_NOTE)
        self.assertEqual(leaks.called_name(DSML), "review_findings_record")
        self.assertEqual(leaks.called_name(cases["json"][0]), "")

    def test_ordinary_answers_are_left_alone(self) -> None:
        answers = [
            "已用 review_findings_record 记入 5 条问题，已在图上标出；另有 2 条待确认。",
            "| 序号 | 问题 | 图号 |\n|---|---|---|\n| 1 | 墙厚 250 与图纸 300 不符 | 07/33 |",
            "梯子筋间距<1500mm，竖向筋间距 ≤ 200mm；条件 a<b 时取小值。",
            "示例：{\"title\": \"保护层\", \"category\": \"drawing_conflict\", \"severity\": \"high\"}",
            "已记入问题（finding_ids 见问题库），evidence 中引用了 01/33 句柄 94109。",
            "<invoke name=\"some_other_tool\"> 与 functions.unknown_tool 不是本会话的工具。",
            "```python\nprint({'a': 1})\n```",
            "",
        ]
        for text in answers:
            with self.subTest(text[:20]):
                self.assertIsNone(leak_start(text, known))
                self.assertEqual(strip_leak(text, known), text)
        two_keys = "{\"inbox_entry_id\": \"inbox:reference:ab12\", \"findings\": []}"
        self.assertIsNone(leak_start(two_keys, known))
        self.assertIsNone(leak_start("<invoke name=\"review_findings_record\">"), "unknown without the session's tools")

    def test_nudge(self) -> None:
        text = leaks.nudge("review_findings_record")
        self.assertTrue(is_nudge(text) and text.startswith(NUDGE_MARK))
        self.assertIn("review_findings_record", text)
        self.assertFalse(is_nudge("请重新提交"))


def chunk(seq: int, text: str, *, step: int = 1, turn: int = 1, kind: str = "text-delta") -> dict:
    return {"type": "assistant/chunk", "seq": seq, "data": {"turn": turn, "step": step, "chunk": {"type": kind, "text": text}}}


def message(seq: int, text: str, *, step: int = 1, turn: int = 1) -> dict:
    content = [{"type": "reasoning", "text": "想"}, {"type": "text", "text": text}]
    return {"type": "assistant/message", "seq": seq, "data": {"turn": turn, "step": step, "message": {"role": "assistant", "content": content}}}


def user(seq: int, text: str, *, turn: int = 1) -> dict:
    return {"type": "user/message", "seq": seq, "data": {"turn": turn, "role": "user", "content": [{"type": "text", "text": text}],
                                                          "source": {"kind": "user"}}}


class CleanEventTests(unittest.TestCase):
    def test_streamed_call_is_cut_from_where_it_starts(self) -> None:
        cut = DSML.index("<｜DSML｜")
        pieces = [DSML[:cut - 3], DSML[cut - 3:cut + 4], DSML[cut + 4:cut + 40], DSML[cut + 40:]]
        events = [chunk(n, piece) for n, piece in enumerate(pieces, 1)] + [
            {"type": "assistant/chunk", "seq": 5, "data": {"turn": 1, "step": 1, "chunk": {"type": "block-end", "block": {"type": "text", "text": DSML}}}},
            message(6, DSML),
        ]
        cleaned = clean_events(events, sessions._dsh_message_text, known)
        self.assertEqual("".join(event["data"]["chunk"]["text"] for event in cleaned[:4]), DSML[:cut])
        self.assertEqual(cleaned[4]["data"]["chunk"]["block"]["text"], f"{BEFORE}\n\n{LEAK_NOTE}")
        content = cleaned[5]["data"]["message"]["content"]
        self.assertEqual(content, [{"type": "reasoning", "text": "想"}, {"type": "text", "text": f"{BEFORE}\n\n{LEAK_NOTE}"}])
        self.assertEqual(events[5]["data"]["message"]["content"][1]["text"], DSML, "the history itself is left as it was")

    def test_ordinary_events_pass_unchanged_and_the_nudge_is_the_bridges(self) -> None:
        events = [user(1, "审一下方案"), chunk(2, "墙厚"), chunk(3, " 300mm"), message(4, "墙厚 300mm"),
                  chunk(5, "下一步", step=2), message(6, "下一步", step=2)]
        self.assertEqual(clean_events(events, sessions._dsh_message_text, known), events)
        (cleaned,) = clean_events([user(7, leaks.nudge(), turn=2)], sessions._dsh_message_text, known)
        self.assertEqual(cleaned["data"]["source"], {"kind": "bridge", "form": "nudge"})
        self.assertTrue(sessions.is_runtime_context_user_message(user(7, leaks.nudge())["data"]))


class FakeHost:
    def __init__(self) -> None:
        self.entries: list[dict] = []
        self.prompts: list[str] = []
        self.fail = False

    def session_history(self, session_id, *, before_seq=None, max_messages=None) -> dict:
        return {"events": [{"event": event} for event in self.entries], "hasMore": False}

    def session_prompt(self, session_id, content, *, mode=None) -> dict:
        if self.fail:
            raise sessions.DshHostError("unavailable", "down")
        self.prompts.append(content)
        return {}


def turn(number: int, *events: dict) -> list[dict]:
    start = {"type": "turn/start", "seq": events[0]["seq"] - 1, "data": {"turn": number}}
    end = {"type": "turn/end", "seq": events[-1]["seq"] + 1, "data": {"turn": number, "reason": {"kind": "completed"}}}
    return [start, *events, end]


def tool_call(seq: int, call: str, *, turn: int = 1) -> list[dict]:
    return [
        {"type": "tool/call", "seq": seq, "data": {"turn": turn, "callId": call, "name": "review_findings_record", "arguments": {}}},
        {"type": "tool/result", "seq": seq + 1, "data": {"turn": turn, "callId": call, "content": [{"type": "text", "text": "{\"ok\": true}"}]}},
    ]


class NudgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.host = FakeHost()
        hub = sessions.SessionHub.__new__(sessions.SessionHub)
        hub._dsh_host = self.host
        hub._trace_heads = {}
        hub._upsert_index = lambda session: None
        self.hub = hub
        self.session = sessions.SessionState(
            session_id="desktop:demo:1", project_id="demo", drawing_id="d1", region_id=None, sheet_ref=None,
            disciplines=[], skill_ids=(), allowed_object_types=(), provider="deepseek-v4-flash",
            runtime_root=Path(self._tmp.name), project_ref="p", dsh_session_id="dsh-1",
        )
        self.session.turns.append(sessions.TurnRecord(turn_id="turn-1", text="审一下方案"))
        self.session.status, self.session.busy, self.session.awaiting_turn_end = "running", True, True
        patcher = mock.patch.object(sessions, "_known_tool", known)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def poll(self) -> dict:
        return self.hub._dsh_events(self.session, 0)

    def answers(self, reply: dict) -> list[str]:
        return [item["text"] for item in reply["chat_items"] if item["kind"] == "assistant"]

    def test_one_nudge_then_the_turn_after_it_completes_the_session(self) -> None:
        self.host.entries = turn(1, user(2, "审一下方案"), *tool_call(3, "c1"), message(5, DSML))
        reply = self.poll()
        self.assertEqual((reply["status"], len(self.host.prompts)), ("running", 1))
        self.assertTrue(is_nudge(self.host.prompts[0]) and "review_findings_record" in self.host.prompts[0])
        self.assertEqual(self.answers(reply), [f"{BEFORE}\n\n{LEAK_NOTE}"])
        self.assertNotIn("DSML", json.dumps(reply["dsh_events"], ensure_ascii=False))
        self.assertEqual(self.poll()["status"], "running", "no new turn yet: still waiting for the nudge's")
        self.assertEqual(len(self.host.prompts), 1)

        self.host.entries += turn(2, user(9, self.host.prompts[0], turn=2), *tool_call(10, "c2", turn=2),
                                  message(12, "已记入 1 条问题。", turn=2))
        reply = self.poll()
        self.assertEqual((reply["status"], reply["stop_reason"]), ("completed", "completed"))
        self.assertEqual(self.answers(reply)[-1], "已记入 1 条问题。")
        self.assertEqual([item["text"] for item in reply["chat_items"] if item["kind"] == "user"], ["审一下方案"])
        self.assertEqual(self.session.turn_base + len(self.session.turns), 2)
        self.assertIsNone(self.session.nudge_after_seq)

    def test_a_second_leak_is_not_nudged_again(self) -> None:
        self.host.entries = turn(1, user(2, "审一下方案"), message(3, DSML))
        self.poll()
        self.host.entries += turn(2, user(6, self.host.prompts[0], turn=2), message(7, DSML, turn=2))
        reply = self.poll()
        self.assertEqual((reply["status"], len(self.host.prompts)), ("completed", 1))
        self.assertEqual(self.answers(reply)[-1], f"{BEFORE}\n\n{LEAK_NOTE}")

    def test_ordinary_answers_and_failed_nudges_complete(self) -> None:
        self.host.entries = turn(1, user(2, "审一下方案"), message(3, DSML), *tool_call(4, "c1"), message(6, "已记入。"))
        self.assertEqual(self.poll()["status"], "completed")
        self.assertEqual(self.host.prompts, [], "a call after the leaked text: the answer is the last message")

        self.session.status, self.session.busy, self.session.awaiting_turn_end = "running", True, True
        self.session.turns.append(sessions.TurnRecord(turn_id="turn-2", text="再审"))
        self.host.entries += turn(2, user(9, "再审", turn=2), message(10, DSML, turn=2))
        self.host.fail = True
        with self.assertLogs(sessions.logger, "WARNING"):
            reply = self.poll()
        self.assertEqual((reply["status"], self.session.busy, self.session.turns[-1].status), ("completed", False, "completed"))
        self.assertEqual((self.session.turn_base, self.session.nudge_after_seq), (0, None))
        self.assertEqual(self.poll()["status"], "completed")


if __name__ == "__main__":
    unittest.main()
