import assert from "node:assert/strict";
import { registerHooks } from "node:module";

// project.ts imports "./envelopeView" extensionless, the way Vite resolves it.
// Node needs the extension, so put it back at resolve time; without this the
// test can only reach project.ts through a bundler.
//
// This hook exists for the dynamic import below and nothing else. A new test
// should not copy it by reflex: the other tests here need no hook because
// their subject has no relative imports, and a hook duplicated across files is
// test infrastructure that nobody agreed to maintain. Check whether you
// actually need it first.
registerHooks({
  resolve(specifier, context, nextResolve) {
    try {
      return nextResolve(specifier, context);
    } catch (error) {
      if (error?.code === "ERR_MODULE_NOT_FOUND" && /^\.{1,2}\/[^.]*$/.test(specifier)) {
        return nextResolve(`${specifier}.ts`, context);
      }
      throw error;
    }
  },
});

const { projectTranscript, sheetNumbersFromEvents } = await import("./project.ts");

const assistantMessage = (turn, text, seq) => ({
  seq,
  type: "assistant/message",
  data: { turn, message: { content: [{ type: "text", text }] } },
});

// One turn, two replies: the model answers, calls a tool, then answers again.
const twoRepliesOneTurn = projectTranscript([
  { seq: 1, type: "turn/start", data: { turn: 1 } },
  { seq: 2, type: "user/message", data: { turn: 1, text: "3 轴在哪" } },
  assistantMessage(1, "先查一下轴网。", 3),
  {
    seq: 4,
    type: "tool/call",
    data: { turn: 1, call_id: "call-a", name: "ui.selection.resolve", arguments: {} },
  },
  {
    seq: 5,
    type: "tool/result",
    data: { turn: 1, call_id: "call-a", content: [{ type: "text", text: "{}" }] },
  },
  assistantMessage(1, "3 轴在 B03 图上。", 6),
  { seq: 7, type: "turn/end", data: { turn: 1 } },
]);

const assistants = twoRepliesOneTurn.items.filter((item) => item.kind === "assistant");
assert.equal(assistants.length, 2, "both replies of the turn must survive projection");
assert.equal(assistants[0].blocks[0].text, "先查一下轴网。");
assert.equal(assistants[1].blocks[0].text, "3 轴在 B03 图上。");
assert.notEqual(
  assistants[0].key,
  assistants[1].key,
  "two assistant bubbles in one turn must not share a React key",
);

const keys = twoRepliesOneTurn.items.map((item) => item.key);
assert.equal(new Set(keys).size, keys.length, `transcript keys must be unique: ${keys.join(", ")}`);

// Three replies in one turn: the ordinal has to keep growing, not alternate.
const threeRepliesOneTurn = projectTranscript([
  { seq: 1, type: "turn/start", data: { turn: 2 } },
  assistantMessage(2, "一", 2),
  assistantMessage(2, "二", 3),
  assistantMessage(2, "三", 4),
  { seq: 5, type: "turn/end", data: { turn: 2 } },
]);
const threeKeys = threeRepliesOneTurn.items
  .filter((item) => item.kind === "assistant")
  .map((item) => item.key);
assert.equal(threeKeys.length, 3);
assert.equal(new Set(threeKeys).size, 3, `three replies need three keys: ${threeKeys.join(", ")}`);

// A finalized reply and a still-streaming one from another turn also stay apart.
const mixed = projectTranscript([
  { seq: 1, type: "turn/start", data: { turn: 3 } },
  assistantMessage(3, "答完了", 2),
  { seq: 3, type: "turn/end", data: { turn: 3 } },
  { seq: 4, type: "turn/start", data: { turn: 4 } },
  {
    seq: 5,
    type: "assistant/chunk",
    data: { turn: 4, chunk: { type: "text-delta", text: "还在写" } },
  },
]);
const mixedKeys = mixed.items.map((item) => item.key);
assert.equal(new Set(mixedKeys).size, mixedKeys.length);
assert.equal(mixed.running, true);

// "thinking" is another provider's name for reasoning: it folds into the
// collapsed reasoning row rather than rendering as answer text.
{
  const { items } = projectTranscript([
    { seq: 1, type: "turn/start", data: { turn: 5 } },
    {
      seq: 2,
      type: "assistant/message",
      data: {
        turn: 5,
        message: {
          content: [
            { type: "thinking", thinking: "Let me check sheet 06/33." },
            { type: "text", text: "06/33 有 2 处问题。" },
          ],
        },
      },
    },
    { seq: 3, type: "turn/end", data: { turn: 5 } },
  ]);
  const [reply] = items.filter((item) => item.kind === "assistant");
  assert.deepEqual(reply.blocks.map((block) => block.kind), ["reasoning", "text"]);
  assert.equal(reply.blocks[0].text, "Let me check sheet 06/33.");
  const streaming = projectTranscript([
    { seq: 1, type: "turn/start", data: { turn: 6 } },
    { seq: 2, type: "assistant/chunk", data: { turn: 6, chunk: { type: "thinking-delta", text: "Checking" } } },
  ]);
  assert.deepEqual(streaming.items[0].blocks, [{ kind: "reasoning", text: "Checking" }]);
}

// Formal sheet numbers are learned only from review results that take them
// from the sheet catalog.
{
  const toolResult = (seq, envelope) => ({
    seq,
    type: "tool/result",
    data: {
      turn: 7,
      call_id: `call-${seq}`,
      content: [{ type: "text", text: `${envelope.summary}\n${JSON.stringify(envelope)}` }],
    },
  });
  const numbers = sheetNumbersFromEvents([
    toolResult(1, {
      status: "ok",
      summary: "已在 06/33《水池处筏板基础底板配筋图》标出 2 条问题。",
      capability_id: "ui.reveal_findings",
      data: { drawing_id: "6D8D4", drawing_number: "06/33", revealed: [] },
    }),
    toolResult(2, {
      status: "ok",
      summary: "共 1 条。",
      capability_id: "review.findings.list",
      data: { findings: [{ finding_id: "rf-1", evidence: [{ drawing_id: "84194", drawing_number: "04/33" }] }] },
    }),
    toolResult(3, {
      status: "ok",
      summary: "图头。",
      capability_id: "ground.sheet_headers",
      data: { items: [{ drawing_id: "9F9", drawing_number: "S-9" }] },
    }),
    { seq: 4, type: "tool/call", data: { turn: 7, call_id: "call-4", name: "plan_read", arguments: { drawing_number: "x" } } },
  ]);
  assert.deepEqual(numbers, { "6D8D4": "06/33", "84194": "04/33" });
}
