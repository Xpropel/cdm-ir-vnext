#!/usr/bin/env node
/**
 * DEV-ONLY headless API-parity check against the REAL desktop bridge.
 * Mirrors renderer boot fetches in desktop/renderer/src/api/bridge.ts.
 * Not used by production.
 */
import { execFileSync, spawn } from "node:child_process";
import { mkdtempSync, readFileSync, existsSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const REPO_ROOT = join(dirname(fileURLToPath(import.meta.url)), "../..");
const BRIDGE_FILE = join(REPO_ROOT, ".runtime", "desktop-bridge.json");
const ORIGIN_FALLBACK = "http://127.0.0.1:18765";

function envText(name) {
  return String(process.env[name] || "").trim();
}

function envList(name) {
  return envText(name)
    .split(":")
    .map((item) => item.trim())
    .filter(Boolean);
}

function loadOptionalProfile() {
  const path = envText("CDM_IR_LIVE_PROFILE");
  if (!path || !existsSync(path)) return {};
  try {
    const payload = JSON.parse(readFileSync(path, "utf8"));
    return payload && typeof payload === "object" ? payload : {};
  } catch {
    return {};
  }
}

const PROFILE = loadOptionalProfile();
let PROJECT_ID = envText("CDM_IR_LIVE_PROJECT_ID") || String(PROFILE.default_project_id || "");
let DRAWING_ID = envText("CDM_IR_LIVE_DRAWING_ID") || String(PROFILE.default_drawing_id || "");
let REGION_ID = envText("CDM_IR_LIVE_REGION_ID") || String(PROFILE.default_region_id || "");
const EXPECTED_PROJECT_IDS = envList("CDM_IR_EXPECTED_PROJECT_IDS").length
  ? envList("CDM_IR_EXPECTED_PROJECT_IDS")
  : Array.isArray(PROFILE.expected_project_ids)
    ? PROFILE.expected_project_ids.map(String)
    : [];
const PNG_MAGIC = Buffer.from([0x89, 0x50, 0x4e, 0x47]);

function readOrigin() {
  if (existsSync(BRIDGE_FILE)) {
    const raw = JSON.parse(readFileSync(BRIDGE_FILE, "utf8"));
    if (typeof raw.origin === "string" && raw.origin) return raw.origin.replace(/\/$/, "");
    if (typeof raw.port === "number") return `http://127.0.0.1:${raw.port}`;
  }
  return ORIGIN_FALLBACK;
}

const ORIGIN = process.env.CDM_DESKTOP_BRIDGE_ORIGIN || readOrigin();

function readServiceVersion() {
  const src = readFileSync(join(REPO_ROOT, "cdm_ir/vnext/server.py"), "utf8");
  const match = src.match(/SERVICE_VERSION\s*=\s*"([^"]+)"/);
  return match ? match[1] : "1.3.0";
}

function versionAtLeast(actual, minimum) {
  const left = String(actual || "")
    .split(".")
    .map((part) => Number.parseInt(part, 10) || 0);
  const right = String(minimum || "")
    .split(".")
    .map((part) => Number.parseInt(part, 10) || 0);
  const n = Math.max(left.length, right.length);
  for (let i = 0; i < n; i += 1) {
    if ((left[i] || 0) > (right[i] || 0)) return true;
    if ((left[i] || 0) < (right[i] || 0)) return false;
  }
  return true;
}

const SERVICE_VERSION = readServiceVersion();

function fail(step, reason, extra) {
  const suffix = extra ? ` ${JSON.stringify(extra)}` : "";
  console.log(`FAIL  ${step}: ${reason}${suffix}`);
  return false;
}

function pass(step, detail) {
  console.log(detail ? `PASS  ${step}: ${detail}` : `PASS  ${step}`);
  return true;
}

function isObj(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isStr(value) {
  return typeof value === "string";
}

function isNum(value) {
  return typeof value === "number" && Number.isFinite(value);
}

function isBool(value) {
  return typeof value === "boolean";
}

async function api(path, init = {}, origin = ORIGIN) {
  const url = `${origin}${path}`;
  const headers = {
    Accept: "application/json",
    Origin: "http://127.0.0.1:5173",
    ...(init.body ? { "Content-Type": "application/json" } : {}),
    ...init.headers,
  };
  const response = await fetch(url, { ...init, headers });
  const cors = response.headers.get("access-control-allow-origin");
  let envelope;
  try {
    envelope = await response.json();
  } catch (error) {
    throw new Error(`non-JSON ${response.status} ${path}: ${error}`);
  }
  return { status: response.status, cors, envelope };
}

function unwrap(step, status, envelope, expectedStatus) {
  if (!isObj(envelope)) return { ok: false, reason: "envelope is not an object" };
  if (!isStr(envelope.request_id)) return { ok: false, reason: "missing request_id" };
  if (envelope.ok !== true) {
    return {
      ok: false,
      reason: `ok=false status=${status} ${envelope.error?.code || ""} ${envelope.error?.message || ""}`,
    };
  }
  if (status !== expectedStatus) {
    return { ok: false, reason: `HTTP ${status} expected ${expectedStatus}` };
  }
  return { ok: true, result: envelope.result };
}

function checkProject(item) {
  if (!isObj(item)) return "project is not an object";
  for (const key of [
    "project_id",
    "title",
    "readonly_root",
  ]) {
    if (!isStr(item[key])) return `${key} must be string`;
  }
  if (!Array.isArray(item.disciplines) || !item.disciplines.every(isStr)) {
    return "disciplines must be string[]";
  }
  for (const key of ["sheet_count", "working_set_count", "preview_png_count"]) {
    if (!isNum(item[key])) return `${key} must be number`;
  }
  for (const key of ["has_presenter_view", "has_building_model"]) {
    if (!isBool(item[key])) return `${key} must be boolean`;
  }
  return null;
}

function checkSheet(item) {
  if (!isObj(item)) return "sheet is not an object";
  if (!isStr(item.drawing_id) || !isStr(item.title)) return "drawing_id/title must be string";
  if (!isStr(item.sheet_ref)) return "sheet_ref must be string (not null)";
  if (!isNum(item.entity_count)) return "entity_count must be number";
  if (!isNum(item.scale_factor)) return "scale_factor must be number (not null)";
  if (!isBool(item.has_sheet_png)) return "has_sheet_png must be boolean";
  if (!isNum(item.working_set_count)) return "working_set_count must be number";
  if (!["working_set", "sheet", "unavailable"].includes(item.default_kind)) {
    return `default_kind illegal: ${item.default_kind}`;
  }
  if (!(item.default_region_id === null || isStr(item.default_region_id))) {
    return "default_region_id must be string|null";
  }
  return null;
}

function checkRegion(item) {
  if (!isObj(item)) return "region is not an object";
  for (const key of ["region_id", "label", "geometry_relpath"]) {
    if (!isStr(item[key])) return `${key} must be string`;
  }
  if (!isNum(item.in_count)) return "in_count must be number";
  return null;
}

function checkRender(item) {
  if (!isObj(item)) return "render is not an object";
  if (!isStr(item.project_id) || !isStr(item.drawing_id)) return "project/drawing must be string";
  if (!["sheet", "working_set"].includes(item.kind)) return `kind illegal: ${item.kind}`;
  if (!(item.region_id === null || isStr(item.region_id))) return "region_id must be string|null";
  if (!isNum(item.dpi)) return "dpi must be number";
  if (!["compiler_preview", "shower_cache", "presenter_cache"].includes(item.source)) {
    return `source illegal: ${item.source}`;
  }
  if (!Array.isArray(item.pixel_size) || item.pixel_size.length !== 2 || !item.pixel_size.every(isNum)) {
    return "pixel_size must be [number, number]";
  }
  if (!isStr(item.png_url) || !item.png_url.startsWith("/api/v1/media/")) {
    return "png_url must be a /api/v1/media path";
  }
  if (!isBool(item.cache_hit)) return "cache_hit must be boolean";
  if (!Array.isArray(item.world_xyxy) || item.world_xyxy.length !== 4 || !item.world_xyxy.every(isNum)) {
    return "world_xyxy must be [number, number, number, number]";
  }
  return null;
}

function checkCapability(item) {
  if (!isObj(item)) return "capability is not an object";
  for (const key of ["id", "version", "category", "risk", "purpose"]) {
    if (!isStr(item[key])) return `${key} must be string`;
  }
  for (const key of ["read_only", "deterministic", "enabled"]) {
    if (!isBool(item[key])) return `${key} must be boolean`;
  }
  return null;
}

function checkPlaybook(item) {
  if (!isObj(item)) return "playbook is not an object";
  if (!isStr(item.id) || !isStr(item.version) || !isStr(item.title)) return "id/version/title must be string";
  if (!Array.isArray(item.default_skill_ids) || !item.default_skill_ids.every(isStr)) {
    return "default_skill_ids must be string[]";
  }
  return null;
}

function checkSession(item) {
  if (!isObj(item)) return "session is not an object";
  for (const key of ["session_id", "project_id", "runtime_root", "project_ref", "provider"]) {
    if (!isStr(item[key])) return `${key} must be string`;
  }
  if (!Array.isArray(item.skill_ids) || !item.skill_ids.every(isStr)) return "skill_ids must be string[]";
  if (item.status !== "idle") return `status must be idle, got ${item.status}`;
  return null;
}

function checkMessage(item) {
  if (!isObj(item)) return "message result is not an object";
  if (!isStr(item.session_id) || !isStr(item.turn_id)) return "session_id/turn_id must be string";
  if (item.status !== "running") return `status must be running, got ${item.status}`;
  return null;
}

function checkChatItems(items) {
  if (!Array.isArray(items)) return "chat_items must be array";
  for (const item of items) {
    if (!isObj(item) || !isStr(item.kind)) return "chat_item missing kind";
    if (item.kind === "user") {
      if (!isStr(item.turn_id) || !isStr(item.text)) return "user item shape";
    } else if (item.kind === "tool_card") {
      if (!isStr(item.turn_id) || !isStr(item.call_id) || !isStr(item.capability_id)) {
        return "tool_card missing ids";
      }
      if (!["running", "ok", "failed"].includes(item.status)) return `tool_card status ${item.status}`;
      if (!Array.isArray(item.emitted_refs)) return "emitted_refs must be array";
      if (!(item.ledger_badge === null || isStr(item.ledger_badge))) return "ledger_badge must be string|null";
      if (!isNum(item.sequence)) return "tool_card sequence must be number";
    } else if (item.kind === "assistant") {
      if (!isStr(item.turn_id) || !isStr(item.text)) return "assistant item shape";
      if (!Array.isArray(item.citations)) return "citations must be array";
      if (!isStr(item.stop_reason) && item.stop_reason !== null) return "assistant stop_reason";
    } else if (item.kind === "system") {
      /* optional turn_id/text */
    } else if (item.kind === "display_notice") {
      if (!isStr(item.turn_id) || !isStr(item.call_id) || !isStr(item.text)) {
        return "display_notice missing ids/text";
      }
      if (!isNum(item.sequence)) return "display_notice sequence must be number";
    } else {
      return `unknown chat_item kind ${item.kind}`;
    }
  }
  return null;
}

function encodePath(path) {
  return path
    .split("/")
    .map((seg, index) => (index === 0 && seg === "" ? "" : encodeURIComponent(seg)))
    .join("/")
    .replace(/%40/g, "@");
}

function note(step, detail) {
  console.log(detail ? `NOTE  ${step}: ${detail}` : `NOTE  ${step}`);
  return true;
}

const SESSION_SUMMARY_FIELDS = [
  "session_id",
  "project_id",
  "drawing_id",
  "region_id",
  "title",
  "first_message",
  "created_at",
  "updated_at",
  "provider",
  "kind",
  "status",
  "turn_count",
];

function checkSessionSummary(item) {
  if (!isObj(item)) return "session summary is not an object";
  for (const key of ["session_id", "project_id", "drawing_id", "created_at", "updated_at", "provider", "kind", "status"]) {
    if (!isStr(item[key])) return `${key} must be string`;
  }
  if (!(item.region_id === null || isStr(item.region_id))) return "region_id must be string|null";
  if (!(item.title === null || isStr(item.title))) return "title must be string|null";
  if (!(item.first_message === null || isStr(item.first_message))) return "first_message must be string|null";
  if (!isNum(item.turn_count)) return "turn_count must be number";
  for (const key of SESSION_SUMMARY_FIELDS) {
    if (!(key in item)) return `missing field ${key}`;
  }
  return null;
}

function extractJsonObject(text) {
  const raw = String(text || "").trim();
  if (!raw) return null;
  const fenced = raw.match(/```(?:json)?\s*([\s\S]*?)\s*```/i);
  const candidate = fenced ? fenced[1].trim() : raw;
  const start = candidate.indexOf("{");
  const end = candidate.lastIndexOf("}");
  if (start < 0 || end <= start) return null;
  try {
    const value = JSON.parse(candidate.slice(start, end + 1));
    return isObj(value) ? value : null;
  } catch {
    return null;
  }
}

function whichBinary(name) {
  try {
    const found = execFileSync("which", [name], { encoding: "utf8" }).trim();
    return found || "";
  } catch {
    return "";
  }
}

function runCliTimed(command, args, timeoutMs) {
  return new Promise((resolve) => {
    const child = spawn(command, args, {
      stdio: ["ignore", "pipe", "pipe"],
      env: process.env,
    });
    let stdout = "";
    let stderr = "";
    let settled = false;
    const finish = (payload) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve(payload);
    };
    const timer = setTimeout(() => {
      child.kill("SIGTERM");
      setTimeout(() => {
        if (!settled) child.kill("SIGKILL");
      }, 1000);
      finish({ timedOut: true, code: null, stdout, stderr });
    }, timeoutMs);
    child.stdout.on("data", (chunk) => {
      stdout += chunk;
    });
    child.stderr.on("data", (chunk) => {
      stderr += chunk;
    });
    child.on("error", (error) => {
      finish({ timedOut: false, code: -1, stdout, stderr, error: error.message });
    });
    child.on("close", (code) => {
      finish({ timedOut: false, code, stdout, stderr });
    });
  });
}

function probePrompt() {
  return 'Reply with ONLY this JSON object and nothing else: {"answer":{"status":"unknown","answer":"ok","citations":[]}}';
}

function probeNoteReason(result) {
  const blob = `${result.stdout || ""}\n${result.stderr || ""}`.toLowerCase();
  if (result.timedOut) return "timeout 25s";
  if (result.error) return result.error;
  if (/(not logged in|unauthoriz|authentication|auth failed)/.test(blob)) return "not logged in";
  if (result.code !== 0) return `exit ${result.code}`;
  return "unparseable output";
}

async function sleep(ms) {
  await new Promise((resolve) => setTimeout(resolve, ms));
}

const DISPLAY_SKILLS = ["constitution.grounded", "task.display_pilot"];
const UI_STATE_CLIENT = "wp4-integration-client";

function uiSnapshot(overrides = {}) {
  return {
    schema_version: "1.0.0",
    client_id: UI_STATE_CLIENT,
    session_ref: null,
    project_id: PROJECT_ID,
    connected: true,
    view_mode: "2d",
    drawing_id: DRAWING_ID,
    region_id: REGION_ID,
    render_kind: "working_set",
    sheet_title: "屋面梁配筋图",
    viewport: { zoom: 1.0, pan_x: 0.0, pan_y: 0.0 },
    readiness_3d: { ready: false, interactive: false, reason_codes: ["missing_building_model"] },
    last_command: null,
    updated_at: new Date(Date.now() + 2000).toISOString(),
    ...overrides,
  };
}

function toolResultOutput(events, toolName) {
  for (const event of events || []) {
    const result = event?.payload?.tool_result;
    if (!isObj(result) || result.tool_name !== toolName) continue;
    const output = isObj(result.output) ? result.output : {};
    return isObj(output.result) ? output.result : output;
  }
  return null;
}

async function pollSessionDone(sessionId, timeoutMs = 30000, origin = ORIGIN) {
  const deadline = Date.now() + timeoutMs;
  let last = null;
  while (Date.now() < deadline) {
    const { status, envelope } = await api(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/events?after_sequence=0`,
      {},
      origin,
    );
    const unwrapped = unwrap("session_poll", status, envelope, 200);
    if (!unwrapped.ok) throw new Error(unwrapped.reason);
    last = unwrapped.result;
    if (last.status !== "running") return last;
    await sleep(250);
  }
  throw new Error(`session ${sessionId} still running`);
}

async function createScriptedSession(skillIds, origin = ORIGIN) {
  const { status, envelope } = await api(
    "/api/v1/sessions",
    {
      method: "POST",
      body: JSON.stringify({
        project_id: PROJECT_ID,
        drawing_id: DRAWING_ID,
        region_id: REGION_ID,
        skill_ids: skillIds,
        allowed_object_types: ["axis"],
        provider: "scripted",
        import_ground: false,
      }),
    },
    origin,
  );
  const unwrapped = unwrap("session_create", status, envelope, 200);
  if (!unwrapped.ok) throw new Error(unwrapped.reason);
  return unwrapped.result.session_id;
}

async function postTurn(sessionId, text, origin = ORIGIN) {
  const { status, envelope } = await api(
    `/api/v1/sessions/${encodeURIComponent(sessionId)}/messages`,
    { method: "POST", body: JSON.stringify({ text }) },
    origin,
  );
  const unwrapped = unwrap("session_message", status, envelope, 202);
  if (!unwrapped.ok) throw new Error(unwrapped.reason);
  return pollSessionDone(sessionId, 30000, origin);
}

async function withIsolatedBridge(fn) {
  const tmp = mkdtempSync(join(tmpdir(), "cdm-wp4-isolated-"));
  const python = process.env.CDM_DESKTOP_PYTHON || "/opt/anaconda3/bin/python";
  const port = "19876";
  const origin = `http://127.0.0.1:${port}`;
  let stderr = "";
  const child = spawn(python, ["-m", "cdm_ir.vnext.server"], {
    cwd: REPO_ROOT,
    env: {
      ...process.env,
      CDM_DESKTOP_BRIDGE_PORT: port,
      PYTHONPATH: REPO_ROOT,
      CDM_DESKTOP_RUNTIME_DIR: tmp,
      PYTHONDONTWRITEBYTECODE: "1",
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  child.stderr.on("data", (chunk) => {
    stderr += chunk;
  });
  try {
    const deadline = Date.now() + 15000;
    let ready = false;
    while (Date.now() < deadline) {
      try {
        const response = await fetch(`${origin}/health`, { signal: AbortSignal.timeout(2000) });
        if (response.ok) {
          ready = true;
          break;
        }
      } catch {
        /* still booting */
      }
      await sleep(300);
    }
    if (!ready) throw new Error(`isolated bridge did not become healthy: ${stderr.trim() || "no stderr"}`);
    return await fn(origin);
  } finally {
    child.kill("SIGTERM");
    setTimeout(() => {
      try {
        child.kill("SIGKILL");
      } catch {
        /* gone */
      }
    }, 1000);
    rmSync(tmp, { recursive: true, force: true });
  }
}

async function readSseCommand({ projectId, clientId, trigger, timeoutMs = 25000 }) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs + 3000);
  try {
    const response = await fetch(
      `${ORIGIN}/api/v1/ui/events?project_id=${encodeURIComponent(projectId)}&client_id=${encodeURIComponent(clientId)}`,
      {
        headers: {
          Accept: "text/event-stream",
          Origin: "http://127.0.0.1:5173",
        },
        signal: controller.signal,
      },
    );
    if (response.status !== 200) throw new Error(`SSE HTTP ${response.status}`);
    const ctype = response.headers.get("content-type") || "";
    if (!ctype.includes("text/event-stream")) throw new Error(`SSE content-type ${ctype}`);
    await sleep(250);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    const pending = (async () => {
      const deadline = Date.now() + timeoutMs;
      while (Date.now() < deadline) {
        const remaining = Math.max(50, deadline - Date.now());
        const slice = await Promise.race([
          reader.read(),
          sleep(remaining).then(() => ({ timeout: true })),
        ]);
        if (slice.timeout || slice.done) break;
        buffer += decoder.decode(slice.value, { stream: true });
        const marker = buffer.indexOf("event: display_command");
        if (marker < 0) continue;
        const dataLine = buffer
          .slice(marker)
          .split("\n")
          .find((line) => line.startsWith("data: "));
        if (dataLine) return JSON.parse(dataLine.slice(6));
      }
      throw new Error(`no display_command in SSE buffer=${buffer.slice(0, 240)}`);
    })();
    const triggerResult = await trigger();
    const command = await pending;
    return {
      command,
      triggerResult,
      cors: response.headers.get("access-control-allow-origin"),
    };
  } finally {
    clearTimeout(timer);
    controller.abort();
  }
}

const results = [];
let runtimeDir = "";

async function step(name, fn) {
  try {
    const ok = await fn();
    results.push({ name, ok: Boolean(ok) });
    return Boolean(ok);
  } catch (error) {
    fail(name, error instanceof Error ? error.message : String(error));
    results.push({ name, ok: false });
    return false;
  }
}

await step("health", async () => {
  const { status, envelope } = await api("/health");
  const unwrapped = unwrap("health", status, envelope, 200);
  if (!unwrapped.ok) return fail("health", unwrapped.reason);
  const result = unwrapped.result;
  if (!isObj(result)) return fail("health", "result shape");
  if (!isStr(result.version) || !versionAtLeast(result.version, "1.3.0")) {
    return fail("health", `version=${result.version} (need >=1.3.0, pinned ${SERVICE_VERSION})`);
  }
  if (result.python === "mock") return fail("health", "refusing mock-bridge");
  if (result.service !== "cdm-ir-desktop-bridge") return fail("health", "service");
  if (!isNum(result.display_subscribers)) return fail("health", "display_subscribers");
  if (!isStr(result.runtime_dir)) return fail("health", "runtime_dir");
  runtimeDir = result.runtime_dir;
  return pass("health", `version=${result.version} subscribers=${result.display_subscribers}`);
});

await step("cors_preflight", async () => {
  const response = await fetch(`${ORIGIN}/api/v1/projects`, {
    method: "OPTIONS",
    headers: {
      Origin: "http://127.0.0.1:5173",
      "Access-Control-Request-Method": "GET",
    },
  });
  const allowOrigin = response.headers.get("access-control-allow-origin");
  if (allowOrigin !== "http://127.0.0.1:5173") {
    return fail("cors_preflight", `Allow-Origin=${allowOrigin} status=${response.status}`);
  }
  return pass("cors_preflight", `status=${response.status}`);
});

let projectsOk = false;
await step("projects", async () => {
  const { status, cors, envelope } = await api("/api/v1/projects");
  if (cors !== "http://127.0.0.1:5173") return fail("projects", `CORS missing, got ${cors}`);
  const unwrapped = unwrap("projects", status, envelope, 200);
  if (!unwrapped.ok) return fail("projects", unwrapped.reason);
  const result = unwrapped.result;
  if (!isObj(result) || !isStr(result.outputs_dir) || !Array.isArray(result.projects)) {
    return fail("projects", "result.outputs_dir/projects shape");
  }
  for (const item of result.projects) {
    const err = checkProject(item);
    if (err) return fail("projects", err, item);
  }
  const ids = result.projects.map((item) => item.project_id);
  if (ids.length < 1) {
    return fail("projects", "catalog has no projects", ids);
  }
  if (EXPECTED_PROJECT_IDS.length && EXPECTED_PROJECT_IDS.some((id) => !ids.includes(id))) {
    return fail("projects", "missing expected project ids", { expected: EXPECTED_PROJECT_IDS, ids });
  }
  if (!PROJECT_ID) PROJECT_ID = ids[0];
  if (PROJECT_ID && !ids.includes(PROJECT_ID)) {
    return fail("projects", "selected project missing from catalog", { PROJECT_ID, ids });
  }
  projectsOk = true;
  return pass("projects", `${result.projects.length} projects`);
});

let sheetsOk = false;
await step("sheets", async () => {
  const { status, envelope } = await api(`/api/v1/projects/${encodeURIComponent(PROJECT_ID)}/sheets`);
  const unwrapped = unwrap("sheets", status, envelope, 200);
  if (!unwrapped.ok) return fail("sheets", unwrapped.reason);
  const result = unwrapped.result;
  if (!isObj(result) || result.project_id !== PROJECT_ID || !Array.isArray(result.sheets)) {
    return fail("sheets", "SheetsResult shape");
  }
  for (const item of result.sheets) {
    const err = checkSheet(item);
    if (err) return fail("sheets", err, { drawing_id: item.drawing_id, detail: item[err.split(" ")[0]] });
  }
  if (!Array.isArray(result.sheets) || result.sheets.length < 1) {
    return fail("sheets", "catalog has no sheets");
  }
  if (!DRAWING_ID) DRAWING_ID = result.sheets[0].drawing_id;
  const selected = result.sheets.find((item) => item.drawing_id === DRAWING_ID);
  if (!selected) return fail("sheets", "selected drawing missing", { DRAWING_ID });
  if (REGION_ID && (selected.default_kind !== "working_set" || selected.default_region_id !== REGION_ID)) {
    return fail("sheets", "selected drawing default view", selected);
  }
  if (selected.has_sheet_png !== true) return fail("sheets", "selected drawing has_sheet_png should be true");
  sheetsOk = true;
  return pass("sheets", `${result.sheets.length} sheets, ${DRAWING_ID} default ${selected.default_kind}/${selected.default_region_id || ""}`);
});

let regionsOk = false;
await step("regions", async () => {
  const { status, envelope } = await api(
    `/api/v1/projects/${encodeURIComponent(PROJECT_ID)}/sheets/${encodeURIComponent(DRAWING_ID)}/regions`,
  );
  const unwrapped = unwrap("regions", status, envelope, 200);
  if (!unwrapped.ok) return fail("regions", unwrapped.reason);
  const result = unwrapped.result;
  if (!isObj(result) || result.project_id !== PROJECT_ID || result.drawing_id !== DRAWING_ID) {
    return fail("regions", "RegionsResult ids");
  }
  if (!Array.isArray(result.regions)) return fail("regions", "regions not array");
  for (const item of result.regions) {
    const err = checkRegion(item);
    if (err) return fail("regions", err, item);
  }
  if (!Array.isArray(result.regions) || result.regions.length < 1) {
    return fail("regions", "catalog has no regions", result.regions);
  }
  if (!REGION_ID) REGION_ID = result.regions[0].region_id;
  if (REGION_ID && !result.regions.some((item) => item.region_id === REGION_ID)) {
    return fail("regions", "selected region missing", result.regions.map((item) => item.region_id));
  }
  regionsOk = true;
  return pass("regions", `${result.regions.length} regions`);
});

let pngUrl = "";
await step("render", async () => {
  const qs = new URLSearchParams({
    kind: "working_set",
    region_id: REGION_ID,
    dpi: "96",
  });
  const { status, envelope } = await api(
    `/api/v1/projects/${encodeURIComponent(PROJECT_ID)}/sheets/${encodeURIComponent(DRAWING_ID)}/render?${qs}`,
  );
  const unwrapped = unwrap("render", status, envelope, 200);
  if (!unwrapped.ok) return fail("render", unwrapped.reason);
  const err = checkRender(unwrapped.result);
  if (err) return fail("render", err, unwrapped.result);
  if (unwrapped.result.source !== "shower_cache") {
    return fail("render", `expected shower_cache, got ${unwrapped.result.source}`);
  }
  if (unwrapped.result.region_id !== REGION_ID) {
    return fail("render", `region_id ${unwrapped.result.region_id}`);
  }
  pngUrl = unwrapped.result.png_url;
  return pass("render", `${unwrapped.result.source} ${unwrapped.result.pixel_size.join("x")} cache_hit=${unwrapped.result.cache_hit}`);
});

await step("png", async () => {
  if (!pngUrl) return fail("png", "no png_url from render");
  const encoded = encodePath(pngUrl);
  const response = await fetch(`${ORIGIN}${encoded}`, {
    headers: { Origin: "http://127.0.0.1:5173" },
  });
  if (response.status !== 200) return fail("png", `HTTP ${response.status}`);
  const ctype = response.headers.get("content-type") || "";
  if (!ctype.includes("image/png")) return fail("png", `content-type ${ctype}`);
  const buf = Buffer.from(await response.arrayBuffer());
  if (buf.length < 8 || !buf.subarray(0, 4).equals(PNG_MAGIC)) {
    return fail("png", `missing %PNG magic, bytes=${buf.length}`);
  }
  return pass("png", `${buf.length} bytes ${ctype}`);
});

await step("capabilities", async () => {
  const { status, envelope } = await api(`/api/v1/capabilities?project_id=${encodeURIComponent(PROJECT_ID)}`);
  const unwrapped = unwrap("capabilities", status, envelope, 200);
  if (!unwrapped.ok) return fail("capabilities", unwrapped.reason);
  if (!Array.isArray(unwrapped.result)) return fail("capabilities", "result must be array");
  if (unwrapped.result.length !== 57) return fail("capabilities", `count=${unwrapped.result.length}`);
  for (const item of unwrapped.result) {
    const err = checkCapability(item);
    if (err) return fail("capabilities", err, item);
  }
  const categories = new Set(unwrapped.result.map((item) => item.category));
  for (const needed of [
    "ground_query",
    "deterministic_extract",
    "deterministic_compute",
    "workspace",
    "governance",
    "view",
  ]) {
    if (!categories.has(needed)) return fail("capabilities", `missing category ${needed}`);
  }
  return pass("capabilities", "57 / 6 categories");
});

await step("playbooks", async () => {
  const { status, envelope } = await api("/api/v1/playbooks");
  const unwrapped = unwrap("playbooks", status, envelope, 200);
  if (!unwrapped.ok) return fail("playbooks", unwrapped.reason);
  if (!isObj(unwrapped.result) || !Array.isArray(unwrapped.result.playbooks)) {
    return fail("playbooks", "PlaybooksResult shape");
  }
  for (const item of unwrapped.result.playbooks) {
    const err = checkPlaybook(item);
    if (err) return fail("playbooks", err, item);
  }
  if (!unwrapped.result.playbooks.some((item) => item.id === "axis_grid_pipeline")) {
    return fail("playbooks", "axis_grid_pipeline missing");
  }
  return pass("playbooks", unwrapped.result.playbooks.map((item) => item.id).join(","));
});

let digestPath = "";
await step("intake", async () => {
  const { status, envelope } = await api(`/api/v1/projects/${encodeURIComponent(PROJECT_ID)}/intake`, {
    method: "POST",
    body: JSON.stringify({}),
  });
  const unwrapped = unwrap("intake", status, envelope, 200);
  if (!unwrapped.ok) return fail("intake", unwrapped.reason);
  const result = unwrapped.result;
  if (!isObj(result) || result.playbook_id !== "intake_pipeline") {
    return fail("intake", "playbook_id", result);
  }
  if (result.stop_reason !== "completed") return fail("intake", `stop_reason=${result.stop_reason}`);
  if (!isNum(result.sheet_count) || result.sheet_count < 1) {
    return fail("intake", "sheet_count", result);
  }
  if (result.digest_fresh !== true) return fail("intake", "digest_fresh is not true");
  if (!runtimeDir) return fail("intake", "runtime_dir unknown");
  digestPath = join(runtimeDir, "desktop-projects", PROJECT_ID, "views", "project-digest.json");
  if (!existsSync(digestPath)) return fail("intake", `digest missing ${digestPath}`);
  const digest = JSON.parse(readFileSync(digestPath, "utf8"));
  if (!isObj(digest) || digest.sheet_count !== result.sheet_count) {
    return fail("intake", "digest sheet_count mismatch", { file: digest.sheet_count, http: result.sheet_count });
  }
  if (!Array.isArray(digest.sheets) || !digest.sheets.some((item) => item.drawing_id === DRAWING_ID)) {
    return fail("intake", `digest missing ${DRAWING_ID}`);
  }
  return pass("intake", `sheets=${result.sheet_count} digest=${digestPath}`);
});

let sessionId = "";
await step("session_create", async () => {
  const { status, envelope } = await api("/api/v1/sessions", {
    method: "POST",
    body: JSON.stringify({
      project_id: PROJECT_ID,
      drawing_id: DRAWING_ID,
      region_id: REGION_ID,
      skill_ids: [
        "constitution.grounded",
        "discipline.structure",
        "drawing.structure_plan",
        "task.axis_analysis",
      ],
      allowed_object_types: ["axis"],
      provider: "scripted",
      import_ground: false,
    }),
  });
  const unwrapped = unwrap("session_create", status, envelope, 200);
  if (!unwrapped.ok) return fail("session_create", unwrapped.reason);
  const err = checkSession(unwrapped.result);
  if (err) return fail("session_create", err, unwrapped.result);
  if (!unwrapped.result.runtime_root.includes(".runtime/desktop-projects")) {
    return fail("session_create", "runtime_root is not desktop-projects", unwrapped.result.runtime_root);
  }
  sessionId = unwrapped.result.session_id;
  return pass("session_create", sessionId);
});

await step("session_message", async () => {
  if (!sessionId) return fail("session_message", "no session_id");
  const { status, envelope } = await api(
    `/api/v1/sessions/${encodeURIComponent(sessionId)}/messages`,
    { method: "POST", body: JSON.stringify({ text: "找出这张图的轴线编号" }) },
  );
  const unwrapped = unwrap("session_message", status, envelope, 202);
  if (!unwrapped.ok) return fail("session_message", unwrapped.reason);
  const err = checkMessage(unwrapped.result);
  if (err) return fail("session_message", err, unwrapped.result);
  return pass("session_message", unwrapped.result.turn_id);
});

await step("session_events", async () => {
  if (!sessionId) return fail("session_events", "no session_id");
  const deadline = Date.now() + 30000;
  let last = null;
  while (Date.now() < deadline) {
    const { status, envelope } = await api(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/events?after_sequence=0`,
    );
    const unwrapped = unwrap("session_events", status, envelope, 200);
    if (!unwrapped.ok) return fail("session_events", unwrapped.reason);
    last = unwrapped.result;
    if (!isObj(last) || last.session_id !== sessionId) return fail("session_events", "session_id mismatch");
    if (!["idle", "running", "completed", "failed"].includes(last.status)) {
      return fail("session_events", `status ${last.status}`);
    }
    if (!isNum(last.head_sequence)) return fail("session_events", "head_sequence");
    if (!Array.isArray(last.events)) return fail("session_events", "events not array");
    const chatErr = checkChatItems(last.chat_items);
    if (chatErr) return fail("session_events", chatErr, last.chat_items);
    const hasAssistant = last.chat_items.some((item) => item.kind === "assistant");
    if (last.status !== "running" && hasAssistant) break;
    await sleep(250);
  }
  if (!last) return fail("session_events", "no poll result");
  const kinds = last.chat_items.map((item) => item.kind);
  if (!kinds.includes("user")) return fail("session_events", "missing user", kinds);
  if (!kinds.includes("tool_card")) return fail("session_events", "missing tool_card", kinds);
  if (!kinds.includes("assistant")) return fail("session_events", "missing assistant", kinds);
  const card = last.chat_items.find(
    (item) => item.kind === "tool_card" && item.capability_id === "ground.search_text",
  );
  if (!card) {
    return fail("session_events", "missing ground.search_text tool_card", kinds);
  }
  return pass(
    "session_events",
    `status=${last.status} stop=${last.stop_reason} items=${kinds.join(">")}`,
  );
});

await step("playbook_run", async () => {
  const { status, envelope } = await api("/api/v1/playbooks/run", {
    method: "POST",
    body: JSON.stringify({
      project_id: PROJECT_ID,
      playbook_id: "axis_grid_pipeline",
      drawing_id: DRAWING_ID,
      search_text: "1",
      import_ground: false,
    }),
  });
  const unwrapped = unwrap("playbook_run", status, envelope, 202);
  if (!unwrapped.ok) return fail("playbook_run", unwrapped.reason);
  const accepted = unwrapped.result;
  if (!isObj(accepted) || !isStr(accepted.session_id) || accepted.playbook_id !== "axis_grid_pipeline") {
    return fail("playbook_run", "accepted shape", accepted);
  }
  if (accepted.status !== "running") return fail("playbook_run", `status ${accepted.status}`);
  const deadline = Date.now() + 20000;
  let last = null;
  while (Date.now() < deadline) {
    const ev = await api(
      `/api/v1/sessions/${encodeURIComponent(accepted.session_id)}/events?after_sequence=0`,
    );
    const inner = unwrap("playbook_run", ev.status, ev.envelope, 200);
    if (!inner.ok) return fail("playbook_run", inner.reason);
    last = inner.result;
    if (last.status !== "running") break;
    await sleep(250);
  }
  if (!last || last.status === "running") return fail("playbook_run", "still running");
  const qualifiedEmpty =
    last.stop_reason === "evidence_insufficient" ||
    (Array.isArray(last.committed_refs) && last.committed_refs.length === 0);
  return pass(
    "playbook_run",
    `status=${last.status} stop=${last.stop_reason} committed=${JSON.stringify(last.committed_refs || [])} empty=${qualifiedEmpty}`,
  );
});

await step("sessions_list", async () => {
  await sleep(1100);
  const created = await api("/api/v1/sessions", {
    method: "POST",
    body: JSON.stringify({
      project_id: PROJECT_ID,
      drawing_id: DRAWING_ID,
      region_id: REGION_ID,
      provider: "scripted",
    }),
  });
  const createdOk = unwrap("sessions_list", created.status, created.envelope, 200);
  if (!createdOk.ok) return fail("sessions_list", createdOk.reason);
  const sessionIdListed = createdOk.result?.session_id;
  if (!isStr(sessionIdListed)) return fail("sessions_list", "POST missing session_id");
  const listed = await api("/api/v1/sessions");
  const listedOk = unwrap("sessions_list", listed.status, listed.envelope, 200);
  if (!listedOk.ok) return fail("sessions_list", listedOk.reason);
  if (!isObj(listedOk.result) || !Array.isArray(listedOk.result.sessions)) {
    return fail("sessions_list", "result.sessions must be array");
  }
  for (const item of listedOk.result.sessions) {
    const err = checkSessionSummary(item);
    if (err) return fail("sessions_list", err, { session_id: item?.session_id });
  }
  const found = listedOk.result.sessions.find((item) => item.session_id === sessionIdListed);
  if (!found) {
    return fail("sessions_list", "created session_id missing from GET /sessions", {
      session_id: sessionIdListed,
    });
  }
  return pass("sessions_list", `${listedOk.result.sessions.length} sessions contains ${sessionIdListed}`);
});

await step("ui_state_roundtrip", async () => {
  const snapshot = uiSnapshot();
  const posted = await api("/api/v1/ui/state", {
    method: "POST",
    body: JSON.stringify(snapshot),
  });
  const postedOk = unwrap("ui_state_roundtrip", posted.status, posted.envelope, 200);
  if (!postedOk.ok) return fail("ui_state_roundtrip", postedOk.reason);
  if (postedOk.result?.accepted !== true) return fail("ui_state_roundtrip", "not accepted", postedOk.result);
  const fetched = await api(`/api/v1/ui/state?project_id=${encodeURIComponent(PROJECT_ID)}`);
  const fetchedOk = unwrap("ui_state_roundtrip", fetched.status, fetched.envelope, 200);
  if (!fetchedOk.ok) return fail("ui_state_roundtrip", fetchedOk.reason);
  if (fetchedOk.result?.drawing_id !== DRAWING_ID || fetchedOk.result?.view_mode !== "2d") {
    return fail("ui_state_roundtrip", "snapshot mismatch", fetchedOk.result);
  }
  if (fetchedOk.result?.viewport?.zoom !== 1.0) {
    return fail("ui_state_roundtrip", "viewport.zoom", fetchedOk.result?.viewport);
  }
  return pass("ui_state_roundtrip", `drawing_id=${fetchedOk.result.drawing_id}`);
});

let catalogTurn = null;
await step("show_sheet_blocked", async () => {
  return withIsolatedBridge(async (origin) => {
    const sid = await createScriptedSession(DISPLAY_SKILLS, origin);
    const finished = await postTurn(sid, `给我看 ${DRAWING_ID} 整页`, origin);
    const shown = toolResultOutput(finished.events, "ui.show_sheet");
    if (!isObj(shown)) return fail("show_sheet_blocked", "missing ui.show_sheet tool_result");
    if (shown.status !== "blocked" || shown.reason_code !== "frontend_not_connected") {
      return fail("show_sheet_blocked", "expected blocked/frontend_not_connected", shown);
    }
    const notice = (finished.chat_items || []).find((item) => item.kind === "display_notice");
    if (!notice || !String(notice.text).includes("frontend_not_connected")) {
      return fail("show_sheet_blocked", "missing blocked display_notice", finished.chat_items);
    }
    return pass("show_sheet_blocked", `isolated session=${sid}`);
  });
});

await step("catalog_digest", async () => {
  if (!digestPath || !existsSync(digestPath)) return fail("catalog_digest", "digest missing");
  const digest = JSON.parse(readFileSync(digestPath, "utf8"));
  if (!catalogTurn) {
    const sid = await createScriptedSession(DISPLAY_SKILLS);
    catalogTurn = await postTurn(sid, `给我看 ${DRAWING_ID} 整页`);
  }
  const sheetsOut = toolResultOutput(catalogTurn.events, "ui.catalog.sheets");
  if (!isObj(sheetsOut) || sheetsOut.status !== "ok" || !Array.isArray(sheetsOut.sheets)) {
    return fail("catalog_digest", "catalog.sheets output", sheetsOut);
  }
  const digestIds = (digest.sheets || []).map((item) => item.drawing_id);
  const catalogIds = sheetsOut.sheets.map((item) => item.drawing_id);
  if (digestIds.length < 1 || catalogIds.join("\0") !== digestIds.join("\0")) {
    return fail("catalog_digest", "sheets not served from digest", { digestIds, catalogIds });
  }
  const digestRegions = (digest.regions || []).filter((item) => item.drawing_id === DRAWING_ID);
  if (digestRegions.length < 1) {
    return fail("catalog_digest", "digest has no regions for selected drawing", digestRegions);
  }
  if (REGION_ID && !digestRegions.some((item) => item.region_id === REGION_ID)) {
    return fail("catalog_digest", "digest missing selected region", digestRegions);
  }
  if (!catalogIds.includes(DRAWING_ID)) return fail("catalog_digest", "selected drawing missing from catalog");
  return pass(
    "catalog_digest",
    `sheets=${catalogIds.length} digest_regions=${digestRegions.length} via digest`,
  );
});

await step("ui_sse_ack", async () => {
  const clientId = "wp4-sse-client";
  const seen = await readSseCommand({
    projectId: PROJECT_ID,
    clientId,
    trigger: async () => {
      const sid = await createScriptedSession(DISPLAY_SKILLS);
      return postTurn(sid, `给我看 ${DRAWING_ID} 整页`);
    },
  });
  const command = seen.command;
  if (!isObj(command) || command.action !== "show_sheet") {
    return fail("ui_sse_ack", "command.action", command);
  }
  if (command.drawing_id !== DRAWING_ID || command.view_mode !== "2d") {
    return fail("ui_sse_ack", "command target", command);
  }
  if (command.png_url) return fail("ui_sse_ack", "png_url leaked", command);
  if (!isStr(command.request_id)) return fail("ui_sse_ack", "request_id");
  const shown = toolResultOutput(seen.triggerResult?.events, "ui.show_sheet");
  if (!isObj(shown) || shown.status !== "accepted") {
    return fail("ui_sse_ack", "show_sheet not accepted", shown);
  }
  const notice = (seen.triggerResult?.chat_items || []).find((item) => item.kind === "display_notice");
  if (!notice || !String(notice.text).includes("已为你打开")) {
    return fail("ui_sse_ack", "missing accepted display_notice", seen.triggerResult?.chat_items);
  }
  const acked = await api("/api/v1/ui/ack", {
    method: "POST",
    body: JSON.stringify({
      request_id: command.request_id,
      client_id: clientId,
      status: "applied",
      reason_code: null,
    }),
  });
  const ackedOk = unwrap("ui_sse_ack", acked.status, acked.envelope, 200);
  if (!ackedOk.ok) return fail("ui_sse_ack", ackedOk.reason);
  if (ackedOk.result?.status !== "applied") return fail("ui_sse_ack", "ack status", ackedOk.result);
  const after = await api(`/api/v1/ui/state?project_id=${encodeURIComponent(PROJECT_ID)}`);
  const afterOk = unwrap("ui_sse_ack", after.status, after.envelope, 200);
  if (!afterOk.ok) return fail("ui_sse_ack", afterOk.reason);
  if (afterOk.result?.last_command?.status !== "applied") {
    return fail("ui_sse_ack", "last_command not applied", afterOk.result?.last_command);
  }
  if (afterOk.result?.last_command?.request_id !== command.request_id) {
    return fail("ui_sse_ack", "last_command request_id", afterOk.result?.last_command);
  }
  return pass("ui_sse_ack", `request_id=${command.request_id} title=${command.resolved_title || ""}`);
});

const PROBE_TIMEOUT_MS = 25000;

await step("cursor_probe", async () => {
  const binary = whichBinary("cursor-agent");
  if (!binary) return note("cursor_probe", "cursor-agent not found");
  const workspace = mkdtempSync(join(tmpdir(), "cdm-cursor-probe-"));
  try {
    const result = await runCliTimed(
      binary,
      [
        "-p",
        "--output-format", "text",
        "--mode", "ask",
        "--trust",
        "--workspace", workspace,
        probePrompt(),
      ],
      PROBE_TIMEOUT_MS,
    );
    const parsed = extractJsonObject(result.stdout);
    if (!result.timedOut && result.code === 0 && parsed) {
      return pass("cursor_probe", "parsed JSON object");
    }
    return note("cursor_probe", probeNoteReason(result));
  } finally {
    rmSync(workspace, { recursive: true, force: true });
  }
});

await step("codex_probe", async () => {
  const binary = whichBinary("codex");
  if (!binary) return note("codex_probe", "codex not found");
  const workspace = mkdtempSync(join(tmpdir(), "cdm-codex-probe-"));
  const lastPath = join(workspace, "last.txt");
  try {
    const result = await runCliTimed(
      binary,
      [
        "exec",
        "--skip-git-repo-check",
        "-s", "read-only",
        "--color", "never",
        "--ephemeral",
        "--cd", workspace,
        "-o", lastPath,
        probePrompt(),
      ],
      PROBE_TIMEOUT_MS,
    );
    let text = result.stdout || "";
    if (existsSync(lastPath)) {
      try {
        const fileText = readFileSync(lastPath, "utf8").trim();
        if (fileText) text = fileText;
      } catch {
        /* keep stdout */
      }
    }
    const parsed = extractJsonObject(text);
    if (!result.timedOut && result.code === 0 && parsed) {
      return pass("codex_probe", "parsed JSON object");
    }
    return note("codex_probe", probeNoteReason({ ...result, stdout: text }));
  } finally {
    rmSync(workspace, { recursive: true, force: true });
  }
});

const failed = results.filter((item) => !item.ok);
console.log("---");
console.log(
  failed.length === 0
    ? `ALL PASS (${results.length}) origin=${ORIGIN} projects=${projectsOk} sheets=${sheetsOk} regions=${regionsOk}`
    : `FAILED ${failed.length}/${results.length}: ${failed.map((item) => item.name).join(", ")}`,
);
process.exit(failed.length === 0 ? 0 : 1);
