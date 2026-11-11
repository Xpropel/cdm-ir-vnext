import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { conversationEffect } from "./sessionPolicy.ts";

// Changing what the canvas shows never ends the conversation, whoever asks: the
// agent's show_sheet / reveal_findings, a finding clicked in 问题 or in the plan
// panel, a sheet picked in the file tree, the working-set and full-sheet buttons.
assert.equal(conversationEffect({ kind: "view" }), "keep");

// A new skill preset starts a new conversation.
assert.equal(conversationEffect({ kind: "skill_preset" }), "reset");

// Switching project starts one; adopting the project already shown does not.
assert.equal(conversationEffect({ kind: "project", from: "proj-a", to: "proj-b", restoringHistory: false }), "reset");
assert.equal(conversationEffect({ kind: "project", from: "proj-a", to: "proj-a", restoringHistory: false }), "keep");
assert.equal(conversationEffect({ kind: "project", from: "", to: "proj-a", restoringHistory: false }), "reset");
// Opening a history session of another project adopts that project; the session being opened survives.
assert.equal(conversationEffect({ kind: "project", from: "proj-a", to: "proj-b", restoringHistory: true }), "keep");

// store.ts wiring. The store does not load under node (extensionless imports, DOM), so read its source.
const store = readFileSync(new URL("./store.ts", import.meta.url), "utf8");

function fn(name) {
  const start = store.search(new RegExp(`^(?:export )?(?:async )?function ${name}\\(`, "m"));
  assert.ok(start >= 0, `store.ts has no function ${name}`);
  const end = store.indexOf("\n}\n", start);
  assert.ok(end > start, `store.ts: no end found for ${name}`);
  return store.slice(start, end);
}

// Only the policy drops the conversation.
assert.equal(
  [...store.matchAll(/\bdiscardLiveSession\(\)/g)].length,
  2,
  "discardLiveSession() is defined once and called only from applyConversationPolicy",
);
assert.match(fn("applyConversationPolicy"), /if \(conversationEffect\(action\) === "reset"\) discardLiveSession\(\);/);

// No path that changes the canvas view touches the session, transcript, poll,
// draft, in-flight send or conversation error.
const CONVERSATION_STATE =
  /\b(?:discardLiveSession|stopPolling|sessionPoll|startNewChat|sendGeneration|pendingSendItem)\b|\b(?:sessionId|sessionStatus|chatItems|dshEvents|composer|sending|chatError)\s*:/;
for (const name of [
  "applyDisplayCommandNow",
  "applyRevealFindings",
  "showSheetForFinding",
  "revealStoredFinding",
  "showFindingOnSheet",
  "activatePlanFinding",
  "activateSheet",
  "activateWorkingSet",
  "activateFullSheet",
  "selectSheet",
  "selectWorkingSet",
  "selectFullSheet",
  "loadRender",
  "restoreDrawing",
  "clearInteraction",
]) {
  assert.doesNotMatch(fn(name), CONVERSATION_STATE, `${name} must leave the conversation alone`);
}

// The view switches that used to drop the session ask the policy instead.
for (const name of ["selectSheet", "selectWorkingSet", "selectFullSheet"]) {
  assert.match(fn(name), /applyConversationPolicy\(\{ kind: "view" \}\);/, `${name} asks the policy`);
}
assert.match(fn("setSkillPreset"), /applyConversationPolicy\(\{ kind: "skill_preset" \}\);/);

// A project switch asks the policy once the new project's sheets are in (a failed
// listing switches nothing) and before the project is committed.
const adopt = fn("adoptProject");
assert.match(
  adopt,
  /applyConversationPolicy\(\{ kind: "project", from: state\.projectId, to: projectId, restoringHistory \}\);/,
);
assert.ok(adopt.indexOf("await listSheets(") < adopt.indexOf("applyConversationPolicy("), "policy after the sheet listing");
assert.ok(adopt.indexOf("applyConversationPolicy(") < adopt.indexOf("set({ projectId"), "policy before the commit");
assert.match(fn("restoreDrawing"), /adoptProject\(args\.projectId, \{ restoringHistory: true \}\)/);
for (const name of ["activateSheet", "activateFullSheet"]) {
  assert.match(fn(name), /adoptProject\(projectId\)/, `${name} adopts as a plain project switch`);
}

// Conversation failures land in chatError, which no view path clears; loadError stays the canvas's.
for (const name of ["sendMessage", "cancelChat", "openHistorySession", "startNewChat"]) {
  assert.doesNotMatch(fn(name), /loadError:(?!\s*null\b)/, `${name} reports failures in chatError`);
}
assert.match(fn("discardLiveSession"), /chatError: null/);

// 新对话 and history replace the conversation themselves.
for (const name of ["openHistorySession", "startNewChat"]) {
  assert.match(fn(name), /stopPolling\(\);/, `${name} stops the old poll`);
  assert.match(fn(name), /chatItems: \[\]/, `${name} starts from an empty transcript`);
}

const panel = readFileSync(new URL("../chat-dsh/DshChatPanel.tsx", import.meta.url), "utf8");
assert.match(panel, /const banner = chatError \|\| loadError;/, "the chat banner shows conversation errors first");
assert.match(panel, /<DshTranscript key=\{sessionId \?\? "empty"\}/, "the transcript remounts only for another session");

console.log("sessionPolicy.test.mjs passed");
