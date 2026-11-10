import fs from "node:fs";
import path from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

function runtimeDir(): string {
  const fromEnv =
    process.env.CADH_RUNTIME_DIR
    || process.env.CDM_IR_RUNTIME_DIR
    || process.env.CDM_DESKTOP_RUNTIME_DIR;
  if (fromEnv) return fromEnv;
  return path.resolve(__dirname, "../..", ".runtime");
}

function readJsonOrigin(file: string, fallbackPort: string): string | null {
  try {
    const raw = JSON.parse(fs.readFileSync(file, "utf8")) as { origin?: string; port?: number };
    if (typeof raw.origin === "string") return raw.origin.replace(/\/$/, "");
    if (typeof raw.port === "number") return `http://127.0.0.1:${raw.port}`;
  } catch {
    /* fallback */
  }
  return fallbackPort ? `http://127.0.0.1:${fallbackPort}` : null;
}

function readBridgeOrigin(): string {
  const fromEnv = process.env.VITE_BRIDGE_ORIGIN;
  if (fromEnv) return fromEnv.replace(/\/$/, "");
  const port = process.env.CADH_BRIDGE_PORT || process.env.CDM_DESKTOP_BRIDGE_PORT || "18765";
  return readJsonOrigin(path.join(runtimeDir(), "desktop-bridge.json"), port) ?? `http://127.0.0.1:${port}`;
}

function vitePort(): number {
  const raw = process.env.CADH_UI_PORT || process.env.CADH_VITE_PORT || process.env.CDM_VITE_PORT || process.env.VITE_PORT || "5173";
  const parsed = Number(raw);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 5173;
}

export default defineConfig(() => {
  const origin = readBridgeOrigin();
  return {
    plugins: [react()],
    root: __dirname,
    base: "./",
    server: {
      host: "127.0.0.1",
      port: vitePort(),
      strictPort: true,
    },
    preview: {
      host: "127.0.0.1",
      port: 4173,
    },
    build: {
      outDir: path.resolve(__dirname, "../dist/renderer"),
      emptyOutDir: true,
    },
    define: {
      "import.meta.env.VITE_BRIDGE_ORIGIN": JSON.stringify(origin),
    },
  };
});
