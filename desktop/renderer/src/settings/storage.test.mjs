import assert from "node:assert/strict";
import { DEFAULT_SETTINGS, SETTINGS_VERSION, parseSettings } from "./storage.ts";

// A model run defaults to the bridge's maximum: a plan review with a dozen
// tool calls outlasts 180 s.
assert.equal(DEFAULT_SETTINGS.timeoutSeconds, 600);
assert.equal(parseSettings(null).timeoutSeconds, 600);

// v1 wrote its 180 s default into every save: read that as unset, keep real choices.
const legacy = parseSettings({ v: 1, theme: "light", timeoutSeconds: 180 });
assert.equal(legacy.timeoutSeconds, 600);
assert.equal(legacy.theme, "light", "other fields survive the migration");
assert.equal(legacy.v, SETTINGS_VERSION);
assert.equal(parseSettings({ v: 1, timeoutSeconds: 300 }).timeoutSeconds, 300);
assert.equal(parseSettings({ v: SETTINGS_VERSION, timeoutSeconds: 180 }).timeoutSeconds, 180, "a v2 180 is a choice");
assert.equal(parseSettings({ v: SETTINGS_VERSION, timeoutSeconds: 601 }).timeoutSeconds, 600, "out of range: default");

console.log("storage.test.mjs passed");
