// Lets the real store.ts (and DshChatPanel.tsx) load under Node: the browser
// globals they touch, kept in memory, then the module hooks in hooks.mjs.
// Use as `node --import ./testing/register.mjs`.
import { register } from "node:module";

function memoryStorage() {
  const items = new Map();
  return {
    getItem: (key) => (items.has(key) ? items.get(key) : null),
    setItem: (key, value) => void items.set(key, String(value)),
    removeItem: (key) => void items.delete(key),
    clear: () => items.clear(),
  };
}

globalThis.localStorage = memoryStorage();
globalThis.sessionStorage = memoryStorage();

const { setTimeout: nativeSetTimeout, clearTimeout: nativeClearTimeout } = globalThis;
globalThis.window = {
  // The session poll waits 250 ms between ticks in the app; 5 ms here.
  setTimeout: (fn, ms) => nativeSetTimeout(fn, Math.min(Number(ms) || 0, 5)),
  clearTimeout: (id) => nativeClearTimeout(id),
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
};
globalThis.document = {
  body: { toggleAttribute() {} },
  documentElement: { dataset: {}, style: { setProperty() {} } },
};
globalThis.EventSource = { CONNECTING: 0, OPEN: 1, CLOSED: 2 };

register("./hooks.mjs", import.meta.url);
