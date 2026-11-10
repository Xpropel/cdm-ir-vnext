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

const { projectTranscript } = await import("./project.ts");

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
