import { app, BrowserWindow, ipcMain, screen } from "electron";
import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { parseBridgeHealth, parseHostDescribe } from "./healthParse";

const FALLBACK_ORIGIN = "http://127.0.0.1:18765";
const FALLBACK_DSH_PORT = 13080;
const WINDOW_BG = "#070b12";
const APP_NAME = "Cadh";
/** Must match renderer `--cdm-titlebar-h`. */
const TITLEBAR_HEIGHT = 36;
/** Visual diameter of macOS traffic lights (logical px). */
const TRAFFIC_LIGHT_SIZE = 12;
const TRAFFIC_LIGHT_X = 16;
/** Electron/macOS paints the lights ~2px below `trafficLightPosition.y`. */
const TRAFFIC_LIGHT_NATIVE_Y_OFFSET = 2;

app.setName(APP_NAME);

let bridgeChild: ChildProcess | null = null;
let dshChild: ChildProcess | null = null;

function repoRoot(): string {
  const fromEnv = process.env.CDM_DESKTOP_REPO_ROOT;
  if (fromEnv && fs.existsSync(path.join(fromEnv, "cdm_ir"))) return fromEnv;
  const guessed = path.resolve(__dirname, "../../..");
  if (fs.existsSync(path.join(guessed, "cdm_ir"))) return guessed;
  return guessed;
}

function runtimeDir(): string {
  return (
    process.env.CADH_RUNTIME_DIR
    || process.env.CDM_IR_RUNTIME_DIR
    || process.env.CDM_DESKTOP_RUNTIME_DIR
    || path.join(repoRoot(), ".runtime")
  );
}

function dshPort(): number {
  const raw = process.env.CADH_AGENT_PORT || process.env.DSH_HOST_PORT;
  const parsed = raw ? Number(raw) : FALLBACK_DSH_PORT;
  return Number.isFinite(parsed) && parsed > 0 ? parsed : FALLBACK_DSH_PORT;
}

function readDshFile(): { origin: string; pid?: number } | null {
  const file = path.join(runtimeDir(), "dsh-host.json");
  try {
    const raw = JSON.parse(fs.readFileSync(file, "utf8")) as {
      origin?: string;
      port?: number;
      pid?: number;
    };
    if (typeof raw.origin === "string" && raw.origin.includes("127.0.0.1")) {
      return { origin: raw.origin.replace(/\/$/, ""), pid: raw.pid };
    }
    if (typeof raw.port === "number") {
      return { origin: `http://127.0.0.1:${raw.port}`, pid: raw.pid };
    }
  } catch {
    /* first launch */
  }
  return null;
}

function writeDshHostFile(pid?: number): void {
  const port = dshPort();
  const runtime = runtimeDir();
  fs.mkdirSync(runtime, { recursive: true });
  const payload: { host: string; port: number; origin: string; pid?: number } = {
    host: "127.0.0.1",
    port,
    origin: `http://127.0.0.1:${port}`,
  };
  if (typeof pid === "number" && pid > 0) payload.pid = pid;
  fs.writeFileSync(path.join(runtime, "dsh-host.json"), `${JSON.stringify(payload, null, 2)}\n`);
}

function dshProfile(): string {
  const drawing = path.join(repoRoot(), "desktop", "dsh", "profile", "cdm-drawing");
  return fs.existsSync(drawing) ? "cdm-drawing" : "web";
}

function isStartHostEntry(entry: string): boolean {
  return path.basename(entry) === "start-host.mjs";
}

function resolveDshLaunch(): { command: string; args: string[]; cwd: string; hostWrapper: boolean } | null {
  const root = repoRoot();
  const port = String(dshPort());
  const profile = dshProfile();
  const envEntry = process.env.CDM_DSH_ENTRY;
  if (envEntry && fs.existsSync(envEntry)) {
    if (envEntry.endsWith(".sh")) {
      return { command: envEntry, args: [], cwd: path.dirname(envEntry), hostWrapper: false };
    }
    if (isStartHostEntry(envEntry)) {
      return { command: "node", args: [envEntry], cwd: root, hostWrapper: true };
    }
    return {
      command: envEntry,
      args: ["--profile", profile, "--host", "127.0.0.1", "--port", port],
      cwd: root,
      hostWrapper: false,
    };
  }
  const startHost = path.join(root, "desktop", "dsh", "scripts", "start-host.mjs");
  if (fs.existsSync(startHost)) {
    return { command: "node", args: [startHost], cwd: root, hostWrapper: true };
  }
  const startSh = path.join(root, "desktop", "dsh", "scripts", "start.sh");
  if (fs.existsSync(startSh)) {
    return { command: startSh, args: [], cwd: path.join(root, "desktop", "dsh"), hostWrapper: false };
  }
  const pkg = path.join(root, "desktop", "dsh", "package.json");
  if (fs.existsSync(pkg)) {
    return {
      command: "pnpm",
      args: ["--dir", path.join(root, "desktop", "dsh"), "exec", "dsh", "--profile", profile, "--host", "127.0.0.1", "--port", port],
      cwd: path.join(root, "desktop", "dsh"),
      hostWrapper: false,
    };
  }
  return null;
}

function readBridgeFile(): { origin: string } | null {
  const file = path.join(runtimeDir(), "desktop-bridge.json");
  try {
    const raw = JSON.parse(fs.readFileSync(file, "utf8")) as {
      origin?: string;
      port?: number;
    };
    if (typeof raw.origin === "string" && raw.origin.includes("127.0.0.1")) {
      return { origin: raw.origin.replace(/\/$/, "") };
    }
    if (typeof raw.port === "number") {
      return { origin: `http://127.0.0.1:${raw.port}` };
    }
  } catch {
    /* first launch */
  }
  return null;
}

function resolvePython(): string {
  if (process.env.CADH_PYTHON) return process.env.CADH_PYTHON;
  if (process.env.CDM_DESKTOP_PYTHON) return process.env.CDM_DESKTOP_PYTHON;
  if (process.env.VIRTUAL_ENV) {
    const venv = path.join(process.env.VIRTUAL_ENV, "bin", "python");
    if (fs.existsSync(venv)) return venv;
  }
  if (fs.existsSync("/opt/anaconda3/bin/python3")) return "/opt/anaconda3/bin/python3";
  return "python3";
}

function readHttpBody(res: http.IncomingMessage): Promise<string> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    res.on("data", (chunk) => chunks.push(chunk as Buffer));
    res.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    res.on("error", reject);
  });
}

function probeHealth(origin: string, timeoutMs = 1500): Promise<boolean> {
  return new Promise((resolve) => {
    const url = new URL("/health", origin);
    const req = http.get(
      { hostname: url.hostname, port: url.port, path: url.pathname, timeout: timeoutMs },
      (res) => {
        void readHttpBody(res).then((text) => {
          const statusOk = (res.statusCode ?? 0) >= 200 && (res.statusCode ?? 0) < 300;
          resolve(statusOk && parseBridgeHealth(text));
        }, () => resolve(false));
      },
    );
    req.on("error", () => resolve(false));
    req.on("timeout", () => {
      req.destroy();
      resolve(false);
    });
  });
}

function bridgeFallbackOrigin(): string {
  const recorded = readBridgeFile();
  if (recorded?.origin) return recorded.origin;
  const port = process.env.CADH_BRIDGE_PORT || process.env.CDM_DESKTOP_BRIDGE_PORT;
  if (port && /^\d+$/.test(port)) return `http://127.0.0.1:${port}`;
  return FALLBACK_ORIGIN;
}

async function ensureBridge(): Promise<string> {
  const fallback = bridgeFallbackOrigin();
  if (await probeHealth(fallback)) return fallback;

  const py = resolvePython();
  const root = repoRoot();
  console.log(`[cdm-desktop] spawning bridge: ${py} -m cdm_ir.vnext.server`);
  bridgeChild = spawn(py, ["-m", "cdm_ir.vnext.server"], {
    cwd: root,
    stdio: "ignore",
    detached: true,
    env: process.env,
  });
  bridgeChild.unref();

  for (let i = 0; i < 8; i += 1) {
    const origin = readBridgeFile()?.origin ?? fallback;
    if (await probeHealth(origin)) return origin;
    await new Promise((r) => setTimeout(r, 1000));
  }
  console.warn("[cdm-desktop] bridge not healthy; renderer will use fallback origin");
  return readBridgeFile()?.origin ?? fallback;
}

function probeDshHealth(origin: string, timeoutMs = 1500): Promise<boolean> {
  return new Promise((resolve) => {
    const url = new URL("/api/host.describe", origin);
    const req = http.request(
      {
        hostname: url.hostname,
        port: url.port,
        path: url.pathname,
        method: "POST",
        timeout: timeoutMs,
        headers: { "Content-Type": "application/json" },
      },
      (res) => {
        void readHttpBody(res).then((text) => {
          resolve(parseHostDescribe(text));
        }, () => resolve(false));
      },
    );
    req.on("error", () => resolve(false));
    req.on("timeout", () => {
      req.destroy();
      resolve(false);
    });
    req.end(JSON.stringify({
      type: "client-request",
      rpcId: "desktop-health",
      method: "host.describe",
      payload: {},
    }));
  });
}

async function dshIsHealthy(origin: string): Promise<boolean> {
  return probeDshHealth(origin);
}

async function ensureDsh(): Promise<void> {
  const recorded = readDshFile();
  const fallback = recorded?.origin ?? `http://127.0.0.1:${dshPort()}`;
  if (await dshIsHealthy(fallback)) {
    console.log(`[cdm-desktop] reusing healthy Cadh agent at ${fallback}`);
    return;
  }
  const launch = resolveDshLaunch();
  if (launch === null) {
    console.log("[cdm-desktop] Cadh agent entry missing under desktop/dsh/; chat session create will fail until the conversation kernel is running");
    return;
  }
  const root = repoRoot();
  const port = String(dshPort());
  const runtime = runtimeDir();
  const agentHome = process.env.CADH_AGENT_HOME || process.env.DSH_HOME || path.join(process.env.HOME || root, ".cdm-ir", "dsh");
  const env = {
    ...process.env,
    CADH_AGENT_HOME: agentHome,
    CADH_AGENT_PORT: port,
    CADH_RUNTIME_DIR: runtime,
    DSH_HOME: agentHome,
    DSH_HOST_PORT: port,
    CDM_IR_RUNTIME_DIR: process.env.CDM_IR_RUNTIME_DIR || runtime,
  };
  // start-host.mjs owns dsh-host.json (reuse / stop / daemon pid). Writing the
  // wrapper pid there lets its stop() SIGTERM the launcher.
  if (!launch.hostWrapper) writeDshHostFile();
  console.log(`[cdm-desktop] spawning Cadh agent: ${launch.command} ${launch.args.join(" ")}`);
  dshChild = spawn(launch.command, launch.args, {
    cwd: launch.cwd,
    stdio: "ignore",
    detached: true,
    env,
  });
  dshChild.unref();
  const pid = dshChild.pid;
  if (!launch.hostWrapper && typeof pid === "number") {
    writeDshHostFile(pid);
    fs.writeFileSync(path.join(runtimeDir(), "dev-dsh.pid"), `${pid}\n`);
  }
  for (let i = 0; i < 8; i += 1) {
    const origin = readDshFile()?.origin ?? fallback;
    if (await dshIsHealthy(origin)) {
      console.log(`[cdm-desktop] Cadh agent healthy at ${origin}`);
      return;
    }
    await new Promise((r) => setTimeout(r, 1000));
  }
  console.warn("[cdm-desktop] Cadh agent not healthy; chat session create will error until host.describe succeeds");
}

function attachNavigationGuards(win: BrowserWindow): void {
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  win.webContents.on("will-navigate", (event, url) => {
    try {
      const host = new URL(url).hostname;
      if (host !== "127.0.0.1" && host !== "localhost") event.preventDefault();
    } catch {
      event.preventDefault();
    }
  });
}

function defaultWindowSize(): { width: number; height: number } {
  const { width: workWidth, height: workHeight } = screen.getPrimaryDisplay().workAreaSize;
  return {
    width: Math.max(1280, Math.round(workWidth * 0.85)),
    height: Math.max(800, Math.round(workHeight * 0.85)),
  };
}

function createWindow(bridgeOrigin: string): BrowserWindow {
  const { width, height } = defaultWindowSize();
  const win = new BrowserWindow({
    width,
    height,
    minWidth: 1280,
    minHeight: 800,
    center: true,
    title: APP_NAME,
    titleBarStyle: "hiddenInset",
    trafficLightPosition: {
      x: TRAFFIC_LIGHT_X,
      y: Math.round((TITLEBAR_HEIGHT - TRAFFIC_LIGHT_SIZE) / 2) - TRAFFIC_LIGHT_NATIVE_Y_OFFSET,
    },
    backgroundColor: WINDOW_BG,
    autoHideMenuBar: true,
    ...(process.platform === "darwin" ? { vibrancy: "under-window" as const } : {}),
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
      additionalArguments: [
        `--cdm-bridge-origin=${bridgeOrigin}`,
        `--cdm-dsh-origin=${readDshFile()?.origin ?? `http://127.0.0.1:${dshPort()}`}`,
        "--cdm-theme=dark",
      ],
    },
  });

  attachNavigationGuards(win);

  const devUrl = process.env.VITE_DEV_SERVER_URL;
  if (devUrl) {
    void win.loadURL(devUrl);
  } else {
    void win.loadFile(path.join(__dirname, "../../dist/renderer/index.html"));
  }

  console.log("[cdm-desktop] window created");
  console.log(`[cdm-desktop] bridge origin ${bridgeOrigin}`);
  return win;
}

ipcMain.on("cdm:set-theme", (_event, theme: unknown) => {
  if (theme !== "dark" && theme !== "light") return;
});

app.on("web-contents-created", (_event, contents) => {
  contents.on("will-attach-webview", (event) => event.preventDefault());
  contents.setWindowOpenHandler(() => ({ action: "deny" }));
});

app.whenReady().then(async () => {
  const origin = await ensureBridge();
  await ensureDsh();
  createWindow(origin);
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow(origin);
  });
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit();
});
