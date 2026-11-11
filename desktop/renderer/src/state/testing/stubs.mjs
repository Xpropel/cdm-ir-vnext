// What hooks.mjs serves for react, react/jsx-runtime, CSS and DshChatPanel's
// child components: enough react for store.ts's useApp and for calling
// DshChatPanel() as a plain function, a jsx runtime that returns the element
// tree as objects, CSS modules that map a class to its own name, and children
// that only ever appear as element types.
export function useSyncExternalStore(_subscribe, getSnapshot) {
  return getSnapshot();
}

export function useEffect() {}

export function useMemo(compute) {
  return compute();
}

export const Fragment = Symbol("Fragment");

export function jsx(type, props, key) {
  return { type, props, key };
}

export const jsxs = jsx;

export const DshComposer = () => null;
export const DshTranscript = () => null;
export const HistoryFab = () => null;

export default new Proxy({}, { get: (_target, name) => (typeof name === "string" ? name : undefined) });
