import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { conversationEffect } from "./sessionPolicy.ts";

// Changing what the canvas shows never ends the conversation; a new skill preset
// does, and so does adopting a project other than the conversation's own.
for (const [action, effect] of [
  [{ kind: "view" }, "keep"],
  [{ kind: "skill_preset" }, "reset"],
  [{ kind: "project", conversation: "P1", to: "P2" }, "reset"],
  // Opening P2's history session makes the conversation P2's before P2 is adopted.
  [{ kind: "project", conversation: "P2", to: "P2" }, "keep"],
  [{ kind: "project", conversation: null, to: "P2" }, "keep"],
]) {
  assert.equal(conversationEffect(action), effect, JSON.stringify(action));
}

// The scenarios drive the real store.ts, each in a fresh process started with
// testing/register.mjs, which swaps api/bridge and react for stubs. This file
// is that process's entry too: SCENARIO names the one to run.
const SCENARIO = "SESSION_POLICY_SCENARIO";

let store;
let backend;
let BridgeError;

const state = () => store.getState();
const settle = () => new Promise((resolve) => setTimeout(resolve, 50));
const polls = (sessionId) => backend.count("getSessionEvents", (id) => id === sessionId);
const otherPreset = () => Object.keys(store.SKILL_PRESETS).find((id) => id !== state().skillPreset);

/** The conversation as the chat panel shows it: user and agent messages in order. */
const transcript = () =>
  state()
    .dshEvents.filter((event) => event.type === "user/message" || event.type === "assistant/message")
    .map((event) => event.data.text);

async function eventually(check, what) {
  const deadline = Date.now() + 5000;
  while (!check()) {
    if (Date.now() > deadline) assert.fail(`timed out waiting until ${what}`);
    await new Promise((resolve) => setTimeout(resolve, 5));
  }
}

async function boot() {
  await store.bootstrap();
  await settle();
}

async function send(text) {
  store.setComposer(text);
  await store.sendMessage();
}

/** Texts of the chat panel's error banners, top to bottom. */
function banners(element) {
  if (Array.isArray(element)) return element.flatMap(banners);
  if (!element || typeof element !== "object") return [];
  const { className, children } = element.props ?? {};
  return className === "dsh-chat-error" ? [children] : banners(children);
}

const scenarios = {
  async "the agent's reveal_findings and show_sheet mid-turn keep the conversation"() {
    await boot();
    await send("审查筏板");
    const sessionId = state().sessionId;
    backend.agentSays(sessionId, "正在读方案");
    await eventually(() => transcript().length === 2, "the first agent message arrives");
    const beforeDrawingId = state().drawingId;
    await store.applyDisplayCommand({ request_id: "r1", action: "reveal_findings", project_id: "P1", drawing_id: "P1-B", items: [] });
    assert.equal(state().drawingId, beforeDrawingId, "reveal_findings keeps the user on their current sheet");
    assert.equal(state().findingOverlayVisible, true);
    await store.applyDisplayCommand({ request_id: "r2", action: "show_sheet", view_mode: "2d", project_id: "P1", drawing_id: "P1-C" });
    assert.deepEqual(backend.acks.map((ack) => `${ack.request_id}:${ack.status}`), ["r1:applied", "r2:applied"]);
    assert.equal(state().drawingId, "P1-C");
    backend.agentSays(sessionId, "在 C 上框出 BPB01", { done: true });
    await eventually(() => state().sessionStatus === "completed", "the turn goes on streaming after the switch");
    assert.equal(state().sessionId, sessionId);
    assert.deepEqual(transcript(), ["审查筏板", "正在读方案", "在 C 上框出 BPB01"]);
    await eventually(() => backend.snapshots.at(-1)?.drawing_id === "P1-C", "ui/state reports the sheet now shown");
    assert.equal(backend.snapshots.at(-1).session_ref, sessionId);
  },

  async "a file-tree or region click mid-turn keeps the conversation"() {
    await boot();
    await send("问题");
    const sessionId = state().sessionId;
    backend.agentSays(sessionId, "思考中");
    await eventually(() => transcript().length === 2, "the first agent message arrives");
    await store.activateSheet("P1", "P1-C");
    await store.selectWorkingSet("P1-C-R1");
    await store.selectFullSheet();
    assert.deepEqual([state().drawingId, state().renderKind], ["P1-C", "sheet"]);
    backend.agentSays(sessionId, "答案", { done: true });
    await eventually(() => state().sessionStatus === "completed", "the turn goes on streaming after the switch");
    assert.equal(state().sessionId, sessionId);
    assert.deepEqual(transcript(), ["问题", "思考中", "答案"]);
  },

  async "switching sheets while a message is being sent leaves it sending"() {
    await boot();
    await send("第一问");
    const sessionId = state().sessionId;
    backend.agentSays(sessionId, "答一", { done: true });
    await eventually(() => state().sessionStatus === "completed", "the first turn ends");
    const posting = backend.hold("postMessage");
    store.setComposer("第二问");
    const sending = store.sendMessage();
    await posting.reached;
    await store.activateSheet("P1", "P1-B");
    assert.equal(state().sending, true, "the composer still shows the message as sending");
    posting.release();
    await sending;
    backend.agentSays(sessionId, "答二", { done: true });
    await eventually(() => transcript().at(-1) === "答二", "the second turn arrives in the same conversation");
    assert.deepEqual([state().sessionId, state().sending], [sessionId, false]);
    assert.deepEqual(transcript(), ["第一问", "答一", "第二问", "答二"]);
  },

  async "another project's sheet resets the conversation once that project's sheets have loaded"() {
    await boot();
    await send("问题");
    const sessionId = state().sessionId;
    backend.agentSays(sessionId, "答案");
    await eventually(() => transcript().length === 2, "the agent message arrives");
    const listing = backend.hold("listSheets", (projectId) => projectId === "P2");
    const switching = store.activateSheet("P2", "P2-A");
    await listing.reached;
    assert.deepEqual([state().sessionId, transcript().length], [sessionId, 2], "nothing is reset before P2's sheets arrive");
    listing.release();
    await switching;
    assert.deepEqual(
      [state().projectId, state().sessionId, state().sessionStatus, state().chatItems, state().dshEvents],
      ["P2", null, "idle", [], []],
    );
    const pollsAfterReset = polls(sessionId);
    await settle();
    assert.equal(polls(sessionId), pollsAfterReset, "the old session is no longer polled");
  },

  async "a failed sheet listing for another project keeps the conversation"() {
    await boot();
    await send("问题");
    const sessionId = state().sessionId;
    backend.agentSays(sessionId, "答案");
    await eventually(() => transcript().length === 2, "the agent message arrives");
    backend.failWith("listSheets", new BridgeError("internal", "listing down", 500), (projectId) => projectId === "P2");
    await assert.rejects(store.activateSheet("P2", "P2-A"), /listing down/);
    backend.agentSays(sessionId, "答完", { done: true });
    await eventually(() => state().sessionStatus === "completed", "the turn goes on streaming");
    assert.deepEqual([state().projectId, state().sessionId], ["P1", sessionId]);
    assert.deepEqual(transcript(), ["问题", "答案", "答完"]);
  },

  async "opening another project's history session adopts that project and keeps the session"() {
    await boot();
    await send("问题");
    backend.agentSays(state().sessionId, "旧答案", { done: true });
    await eventually(() => state().sessionStatus === "completed", "the first conversation ends");
    const history = backend.seedSession("H1", { project_id: "P2", drawing_id: "P2-B", turns: [["历史问题", "历史答案"]] });
    await store.openHistorySession(history);
    assert.deepEqual([state().projectId, state().drawingId, state().sessionId], ["P2", "P2-B", "H1"]);
    assert.deepEqual(transcript(), ["历史问题", "历史答案"]);
  },

  async "a send failure stays on the banner across sheet switches until the preset changes"() {
    await boot();
    backend.failWith("postMessage", new BridgeError("bad_request", "模型未配置 API Key", 400));
    await send("问题");
    assert.deepEqual(
      [state().chatError, state().composer, state().sending, state().chatItems],
      ["模型未配置 API Key", "问题", false, []],
      "reported once, on the banner, with the text back in the composer",
    );
    await store.activateSheet("P1", "P1-B");
    assert.deepEqual([state().chatError, state().loadError], ["模型未配置 API Key", null]);
    store.setSkillPreset(otherPreset());
    assert.equal(state().chatError, null);
  },

  async "a failed cancel stays on the banner until a cancel succeeds"() {
    await boot();
    await send("问题");
    const recover = backend.failWith("cancelSession", new BridgeError("internal", "bridge busy", 500));
    await store.cancelChat();
    assert.equal(state().chatError, "bridge busy");
    recover();
    await store.cancelChat();
    assert.equal(state().chatError, null);
  },

  async "a project switch while a message is posting ends that send"() {
    await boot();
    await send("第一问");
    const first = state().sessionId;
    backend.agentSays(first, "答一", { done: true });
    await eventually(() => state().sessionStatus === "completed", "the first turn ends");
    const posting = backend.hold("postMessage");
    store.setComposer("第二问");
    const sending = store.sendMessage();
    await posting.reached;
    await store.activateSheet("P2", "P2-A");
    posting.release();
    await sending;
    await settle();
    assert.deepEqual(
      [state().projectId, state().sessionId, state().sessionStatus, state().sending, state().composer],
      ["P2", null, "idle", false, "第二问"],
      "not left running without a session; the unsent text is back in the composer",
    );
    assert.equal(backend.count("cancelSession", (id) => id === first), 1, "the turn the late message started is stopped");
    await send("新问题");
    assert.equal(backend.session(state().sessionId).body.project_id, "P2", "the next message starts a P2 conversation");
  },

  async "a preset change while the first message's session is being created drops that session"() {
    await boot();
    const creating = backend.hold("createSession");
    store.setComposer("这张图的轴网");
    const sending = store.sendMessage();
    await creating.reached;
    store.setSkillPreset(otherPreset());
    creating.release();
    await sending;
    assert.deepEqual([state().sessionId, state().sending, state().composer], [null, false, "这张图的轴网"]);
    assert.equal(backend.count("postMessage"), 0, "nothing is posted to the old preset's session");
  },

  async "opening a history session survives a file-tree click on its project that lands first"() {
    await boot();
    const history = backend.seedSession("H1", { project_id: "P2", drawing_id: "P2-B", turns: [["历史问题", "历史答案"]] });
    const historyListing = backend.hold("listSheets", (projectId) => projectId === "P2");
    const opening = store.openHistorySession(history);
    await historyListing.reached;
    const clickListing = backend.hold("listSheets", (projectId) => projectId === "P2");
    const clicking = store.activateSheet("P2", "P2-A");
    await clickListing.reached;
    clickListing.release();
    await clicking;
    historyListing.release();
    await opening;
    assert.deepEqual([state().projectId, state().sessionId], ["P2", "H1"]);
    assert.deepEqual(transcript(), ["历史问题", "历史答案"]);
  },

  async "a preset change while 新对话 creates its session drops that session"() {
    await boot();
    const creating = backend.hold("createSession");
    const starting = store.startNewChat();
    await creating.reached;
    const preset = otherPreset();
    store.setSkillPreset(preset);
    creating.release();
    await starting;
    assert.deepEqual([state().sessionId, state().sending, state().skillPreset], [null, false, preset]);
  },

  async "opening a history session while a message is posting ends that send"() {
    await boot();
    await send("第一问");
    const first = state().sessionId;
    backend.agentSays(first, "答一", { done: true });
    await eventually(() => state().sessionStatus === "completed", "the first turn ends");
    const history = backend.seedSession("H1", { project_id: "P1", drawing_id: "P1-B", turns: [["历史问题", "历史答案"]] });
    const posting = backend.hold("postMessage");
    store.setComposer("第二问");
    const sending = store.sendMessage();
    await posting.reached;
    await store.openHistorySession(history);
    posting.release();
    await sending;
    await settle();
    assert.deepEqual([state().sessionId, state().sessionStatus, state().sending], ["H1", "completed", false]);
    assert.deepEqual(transcript(), ["历史问题", "历史答案"]);
    assert.equal(backend.count("cancelSession", (id) => id === first), 1, "the turn the late message started is stopped");
  },

  async "the chat panel shows a conversation error and a canvas error together"() {
    await boot();
    backend.failWith("postMessage", new BridgeError("bad_request", "模型未配置 API Key", 400));
    await send("问题");
    backend.failWith("renderSheet", new BridgeError("internal", "render_failed: P1-B", 500), (args) => args.drawingId === "P1-B");
    await store.activateSheet("P1", "P1-B");
    const { DshChatPanel } = await import("../chat-dsh/DshChatPanel.tsx");
    assert.deepEqual(banners(DshChatPanel()), ["模型未配置 API Key", "render_failed: P1-B"]);
  },
};

if (process.env[SCENARIO]) {
  store = await import("./store.ts");
  ({ backend, BridgeError } = await import("./testing/bridge.mjs"));
  try {
    await scenarios[process.env[SCENARIO]]();
    process.exit(0);
  } catch (error) {
    console.error(error);
    process.exit(1);
  }
} else {
  const run = promisify(execFile);
  const register = fileURLToPath(new URL("./testing/register.mjs", import.meta.url));
  const { NODE_TEST_CONTEXT: _, ...env } = process.env;
  const failed = [];
  await Promise.all(
    Object.keys(scenarios).map(async (name) => {
      try {
        await run(process.execPath, ["--no-warnings", "--import", register, fileURLToPath(import.meta.url)], {
          env: { ...env, [SCENARIO]: name },
          timeout: 60_000,
        });
      } catch (error) {
        failed.push(`✗ ${name}\n${(error.stderr || error.stdout || error.message).trim()}`);
      }
    }),
  );
  assert.equal(failed.length, 0, `\n${failed.join("\n\n")}`);
}
