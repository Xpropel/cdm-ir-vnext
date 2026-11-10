import assert from "node:assert/strict";
import { DEFAULT_SETTINGS, PREFERRED_PROVIDER, pickPreferredProvider } from "./storage.ts";

const row = (id, available = true) => ({ id, available });
const catalog = [row("qwen-flash"), row("qwen38-max"), row("deepseek-v4-flash"), row("my-gateway")];

// The session model when nothing has been picked yet is DeepSeek V4.1 Flash.
assert.equal(PREFERRED_PROVIDER, "deepseek-v4-flash");
assert.equal(DEFAULT_SETTINGS.defaultProvider, PREFERRED_PROVIDER);
assert.equal(pickPreferredProvider(catalog), "deepseek-v4-flash");

// The current pick, then the saved default, win while they are still available.
assert.equal(pickPreferredProvider(catalog, "my-gateway", "qwen38-max"), "my-gateway");
assert.equal(pickPreferredProvider(catalog, "gone", "qwen38-max"), "qwen38-max");
assert.equal(pickPreferredProvider(catalog, "gone", "also-gone"), "deepseek-v4-flash");

// Rows the probe failed do not count.
assert.equal(pickPreferredProvider([row("deepseek-v4-flash", false), row("qwen-flash"), row("qwen38-max")]), "qwen38-max");
assert.equal(pickPreferredProvider([row("qwen-flash"), row("my-gateway")], "deepseek-v4-flash"), "qwen-flash");

// Without V4.1 Flash: the Qwen order, then any other qwen, then whatever is available.
assert.equal(pickPreferredProvider([row("qwen-turbo"), row("qwen-plus")]), "qwen-plus");
assert.equal(pickPreferredProvider([row("my-gateway"), row("qwen-max-latest")]), "qwen-max-latest");
assert.equal(pickPreferredProvider([row("my-gateway"), row("other")]), "my-gateway");

// Nothing available: keep the current pick, else the preferred id.
assert.equal(pickPreferredProvider([], "qwen38-max"), "qwen38-max");
assert.equal(pickPreferredProvider([]), "deepseek-v4-flash");

console.log("preferredProvider.test.mjs passed");
