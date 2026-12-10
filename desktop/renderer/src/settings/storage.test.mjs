import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  DEFAULT_SETTINGS,
  SETTINGS_VERSION,
  TIMEOUT_MAX_SECONDS,
  TIMEOUT_MIN_SECONDS,
  parseSettings,
} from "./storage.ts";

// A model run defaults to the bridge's maximum: a plan review at thinking effort max
// with a dozen tool calls outlasts 600 s.
assert.equal(SETTINGS_VERSION, 3);
assert.equal(DEFAULT_SETTINGS.timeoutSeconds, 900);
assert.equal(parseSettings(null).timeoutSeconds, 900);

// The renderer and the bridge share one range.
const sessions = readFileSync(new URL("../../../../cdm_ir/vnext/desktop_bridge/sessions.py", import.meta.url), "utf8");
assert.equal(Number(/^TIMEOUT_MIN = (\d+)$/m.exec(sessions)?.[1]), TIMEOUT_MIN_SECONDS, "bridge TIMEOUT_MIN");
assert.equal(Number(/^TIMEOUT_MAX = (\d+)$/m.exec(sessions)?.[1]), TIMEOUT_MAX_SECONDS, "bridge TIMEOUT_MAX");
assert.equal(TIMEOUT_MIN_SECONDS, 15);
assert.equal(TIMEOUT_MAX_SECONDS, 900);
const modal = readFileSync(new URL("./SettingsModal.tsx", import.meta.url), "utf8");
const timeoutField = modal.slice(modal.indexOf("<span>超时（秒）</span>"), modal.indexOf("</label>", modal.indexOf("<span>超时（秒）</span>")));
assert.match(timeoutField, /min=\{TIMEOUT_MIN_SECONDS\}/, "the timeout field takes the shared minimum");
assert.match(timeoutField, /max=\{TIMEOUT_MAX_SECONDS\}/, "the timeout field takes the shared maximum");
assert.match(timeoutField, /value < TIMEOUT_MIN_SECONDS \|\| value > TIMEOUT_MAX_SECONDS/, "the timeout field validates the shared range");
assert.doesNotMatch(timeoutField, /\b(?:15|180|600|900)\b/, "no literal bound in the session timeout field");

// v1 wrote its defaults (Qwen 3.8 Max, 180 s) into every save: read those as unset, keep real choices.
const legacy = parseSettings({ v: 1, theme: "light", defaultProvider: "qwen38-max", timeoutSeconds: 180 });
assert.equal(legacy.defaultProvider, DEFAULT_SETTINGS.defaultProvider, "a saved v1 default falls back to the current default");
assert.equal(legacy.timeoutSeconds, 900);
assert.equal(legacy.theme, "light", "other fields survive the migration");
assert.equal(legacy.v, SETTINGS_VERSION);
const unversioned = parseSettings({ defaultProvider: "qwen38-max", timeoutSeconds: 180 });
assert.equal(unversioned.defaultProvider, DEFAULT_SETTINGS.defaultProvider, "unversioned is v1");
assert.equal(unversioned.timeoutSeconds, 900, "unversioned is v1");
assert.equal(parseSettings({ v: 1, timeoutSeconds: 300 }).timeoutSeconds, 300);
assert.equal(parseSettings({ v: 1, timeoutSeconds: 600 }).timeoutSeconds, 600, "a v1 600 is a choice");
assert.equal(parseSettings({ v: 1, defaultProvider: "qwen-plus" }).defaultProvider, "qwen-plus");
assert.equal(parseSettings({ defaultProvider: "qwen-flash" }).defaultProvider, "qwen-flash");

// v2 wrote its defaults (Qwen 3.8 Max, 600 s) into every save the same way.
const v2Saved = parseSettings({ v: 2, theme: "light", fontSizeBase: 14, defaultProvider: "qwen38-max", timeoutSeconds: 600 });
assert.equal(v2Saved.defaultProvider, DEFAULT_SETTINGS.defaultProvider);
assert.equal(v2Saved.timeoutSeconds, 900);
assert.equal(v2Saved.theme, "light", "a theme change is what saved those defaults; it survives");
assert.equal(v2Saved.fontSizeBase, 14);
assert.equal(parseSettings({ v: 2, timeoutSeconds: 180 }).timeoutSeconds, 180, "a v2 180 is a choice");
assert.equal(parseSettings({ v: 2, timeoutSeconds: 300 }).timeoutSeconds, 300);
assert.equal(parseSettings({ v: 2, defaultProvider: "qwen-plus" }).defaultProvider, "qwen-plus");

// v3 values are choices, including the old defaults.
assert.equal(parseSettings({ v: SETTINGS_VERSION, timeoutSeconds: 900 }).timeoutSeconds, 900);
assert.equal(parseSettings({ v: SETTINGS_VERSION, timeoutSeconds: 600 }).timeoutSeconds, 600);
assert.equal(parseSettings({ v: SETTINGS_VERSION, timeoutSeconds: 180 }).timeoutSeconds, 180);
assert.equal(parseSettings({ v: SETTINGS_VERSION, timeoutSeconds: 15 }).timeoutSeconds, 15);
assert.equal(parseSettings({ v: SETTINGS_VERSION, timeoutSeconds: 14 }).timeoutSeconds, 900, "below range: default");
assert.equal(parseSettings({ v: SETTINGS_VERSION, timeoutSeconds: 901 }).timeoutSeconds, 900, "above range: default");
assert.equal(parseSettings({ v: SETTINGS_VERSION, timeoutSeconds: 450.5 }).timeoutSeconds, 900, "not an integer: default");

// DeepSeek V4.1 Flash over Bailian is the default model; a saved choice still wins.
assert.equal(DEFAULT_SETTINGS.defaultProvider, "bailian-deepseek");
assert.equal(parseSettings(null).defaultProvider, "bailian-deepseek");
assert.equal(parseSettings({ v: SETTINGS_VERSION, defaultProvider: "qwen38-max" }).defaultProvider, "qwen38-max");
assert.equal(parseSettings({ v: SETTINGS_VERSION, defaultProvider: "Not An Id!" }).defaultProvider, "bailian-deepseek");

console.log("storage.test.mjs passed");
