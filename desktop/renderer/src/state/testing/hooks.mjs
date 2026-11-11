// Module hooks for register.mjs. api/bridge becomes bridge.mjs; react, CSS and
// DshChatPanel's child components become stubs.mjs; Vite-style extensionless
// imports find their .ts / .tsx file; .tsx is transpiled, since Node only
// strips types from .ts.
import { existsSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { fileURLToPath, pathToFileURL } from "node:url";

const BRIDGE = new URL("./bridge.mjs", import.meta.url).href;
const STUBS = new URL("./stubs.mjs", import.meta.url).href;
const PANEL_CHILDREN = new Set(["./DshComposer", "./DshTranscript", "./HistoryFab"]);

export async function resolve(specifier, context, nextResolve) {
  if (specifier === "react" || specifier === "react/jsx-runtime") return { url: STUBS, shortCircuit: true };
  const relative = specifier.startsWith("./") || specifier.startsWith("../");
  if (!relative || !context.parentURL) return nextResolve(specifier, context);
  if (/(^|\/)api\/bridge(\.ts)?$/.test(specifier)) return { url: BRIDGE, shortCircuit: true };
  if (specifier.endsWith(".css")) return { url: STUBS, shortCircuit: true };
  if (context.parentURL.endsWith("/DshChatPanel.tsx") && PANEL_CHILDREN.has(specifier)) {
    return { url: STUBS, shortCircuit: true };
  }
  if (!/\.[cm]?[jt]sx?$/.test(specifier)) {
    const base = fileURLToPath(new URL(specifier, context.parentURL));
    for (const ext of [".ts", ".tsx"]) {
      if (existsSync(base + ext)) return { url: pathToFileURL(base + ext).href, shortCircuit: true };
    }
  }
  return nextResolve(specifier, context);
}

export async function load(url, context, nextLoad) {
  if (!url.endsWith(".tsx")) return nextLoad(url, context);
  const { default: ts } = await import("typescript");
  const fileName = fileURLToPath(url);
  const { outputText } = ts.transpileModule(await readFile(fileName, "utf8"), {
    fileName,
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  });
  return { format: "module", source: outputText, shortCircuit: true };
}
