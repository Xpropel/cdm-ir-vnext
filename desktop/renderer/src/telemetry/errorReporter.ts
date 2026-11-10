/**
 * Renderer global error reporter.
 *
 * Captures window "error", "unhandledrejection" and console.error, batches
 * them and POSTs to the bridge at /api/v1/logs/client (persisted into
 * .runtime/logs/client.jsonl). Each entry carries a page-state summary
 * (project / drawing / view mode / session) so a blank screen or a failed
 * request leaves a diagnosable trace.
 *
 * On by default in dev. Off switches: VITE_CLIENT_LOG=0 (env) or
 * localStorage "cdm-client-log" = "off". Reporting is best-effort and must
 * never throw or recurse into itself.
 */

import { getBridgeOrigin, getLastRequestId } from "../api/bridge";
import { getState } from "../state/store";

export type ClientLogKind = "error" | "unhandledrejection" | "console.error";

export type ClientLogEntry = {
  ts: string;
  kind: ClientLogKind;
  message: string;
  stack?: string;
  source?: string;
  repeat?: number;
  /** Id of the most recent bridge request when the error fired — joins this
   * entry with bridge-access.jsonl / bridge-app.log for one interaction. */
  last_request_id?: string;
  page: {
    project_id: string;
    drawing_id: string;
    view_mode: string;
    interaction_mode: string;
    session_id: string | null;
    client_id: string;
  };
};

const FLUSH_MS = 3000;
const MAX_QUEUE = 40;
const MAX_BATCH = 20;
const MAX_MESSAGE_CHARS = 4000;
const DEDUPE_WINDOW_MS = 2000;
const FAILURE_PAUSE_MS = 60_000;
const MAX_CONSECUTIVE_FAILURES = 3;

let installed = false;
let queue: ClientLogEntry[] = [];
let flushTimer: number | null = null;
let inConsoleHook = false;
let consecutiveFailures = 0;
let pausedUntil = 0;
let lastKey = "";
let lastKeyAt = 0;
let lastEntry: ClientLogEntry | null = null;

export function clientLogEnabled(): boolean {
  try {
    if (localStorage.getItem("cdm-client-log") === "off") return false;
  } catch {
    /* private mode */
  }
  const flag = import.meta.env.VITE_CLIENT_LOG;
  if (flag === "0" || flag === "off" || flag === "false") return false;
  return true;
}

function clip(text: string): string {
  return text.length > MAX_MESSAGE_CHARS ? `${text.slice(0, MAX_MESSAGE_CHARS)}…` : text;
}

function safeString(value: unknown): string {
  if (typeof value === "string") return value;
  if (value instanceof Error) return `${value.name}: ${value.message}`;
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

function pageSummary(): ClientLogEntry["page"] {
  try {
    const state = getState();
    return {
      project_id: state.projectId,
      drawing_id: state.drawingId,
      view_mode: state.tab,
      interaction_mode: state.interactionMode,
      session_id: state.sessionId,
      client_id: state.clientId,
    };
  } catch {
    return {
      project_id: "",
      drawing_id: "",
      view_mode: "",
      interaction_mode: "",
      session_id: null,
      client_id: "",
    };
  }
}

function enqueue(kind: ClientLogKind, message: string, stack?: string, source?: string): void {
  const now = Date.now();
  const key = `${kind}:${message}`;
  if (key === lastKey && now - lastKeyAt < DEDUPE_WINDOW_MS) {
    if (lastEntry) lastEntry.repeat = (lastEntry.repeat ?? 1) + 1;
    lastKeyAt = now;
    return;
  }
  lastKey = key;
  lastKeyAt = now;
  const entry: ClientLogEntry = {
    ts: new Date().toISOString(),
    kind,
    message: clip(message),
    page: pageSummary(),
  };
  if (stack) entry.stack = clip(stack);
  if (source) entry.source = source;
  const lastRequestId = getLastRequestId();
  if (lastRequestId) entry.last_request_id = lastRequestId;
  lastEntry = entry;
  if (queue.length >= MAX_QUEUE) queue.shift();
  queue.push(entry);
  scheduleFlush();
}

function scheduleFlush(): void {
  if (flushTimer !== null) return;
  flushTimer = window.setTimeout(() => {
    flushTimer = null;
    void flush();
  }, FLUSH_MS);
}

async function flush(options?: { keepalive?: boolean }): Promise<void> {
  if (!queue.length) return;
  if (Date.now() < pausedUntil) {
    if (!options?.keepalive) scheduleFlush();
    return;
  }
  const batch = queue.slice(0, MAX_BATCH);
  queue = queue.slice(batch.length);
  try {
    // Plain Content-Type only: the report POST must stay a CORS "simple"
    // request so it works against any bridge version; the server assigns the
    // upload its own request id, entries carry last_request_id for joins.
    const response = await fetch(`${getBridgeOrigin()}/api/v1/logs/client`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ entries: batch }),
      keepalive: options?.keepalive,
    });
    if (!response.ok) throw new Error(`status ${response.status}`);
    consecutiveFailures = 0;
  } catch {
    consecutiveFailures += 1;
    if (consecutiveFailures >= MAX_CONSECUTIVE_FAILURES) {
      pausedUntil = Date.now() + FAILURE_PAUSE_MS;
      consecutiveFailures = 0;
    }
    // Dropped on failure by design: reporting must not build up retry storms.
  }
  if (queue.length && !options?.keepalive) scheduleFlush();
}

function onWindowError(event: Event): void {
  if (!(event instanceof ErrorEvent)) return; // resource load errors carry no message
  try {
    const source = event.filename
      ? `${event.filename}:${event.lineno ?? 0}:${event.colno ?? 0}`
      : undefined;
    const stack = event.error instanceof Error ? event.error.stack : undefined;
    enqueue("error", safeString(event.message || event.error), stack, source);
  } catch {
    // Throwing from an error listener fires another error event, which lands
    // right back here. Reporting must never be the thing that cascades.
  }
}

function onUnhandledRejection(event: PromiseRejectionEvent): void {
  try {
    const reason = event.reason;
    const stack = reason instanceof Error ? reason.stack : undefined;
    enqueue("unhandledrejection", safeString(reason), stack);
  } catch {
    /* reporter must never throw */
  }
}

function hookConsoleError(): void {
  const original = console.error.bind(console);
  console.error = (...args: unknown[]) => {
    original(...args);
    if (inConsoleHook) return;
    inConsoleHook = true;
    try {
      const message = args.map(safeString).join(" ");
      const firstError = args.find((item): item is Error => item instanceof Error);
      enqueue("console.error", message, firstError?.stack);
    } catch {
      /* reporter must never throw */
    } finally {
      inConsoleHook = false;
    }
  };
}

export function installErrorReporter(): void {
  if (installed || !clientLogEnabled()) return;
  installed = true;
  window.addEventListener("error", onWindowError);
  window.addEventListener("unhandledrejection", onUnhandledRejection);
  hookConsoleError();
  window.addEventListener("beforeunload", () => {
    void flush({ keepalive: true });
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") void flush({ keepalive: true });
  });
}

/** Manual reporting entry point for feature code (best-effort, never throws). */
export function reportClientError(message: string, stack?: string): void {
  if (!installed) return;
  try {
    enqueue("error", message, stack);
  } catch {
    /* ignore */
  }
}
