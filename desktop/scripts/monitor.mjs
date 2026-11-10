#!/usr/bin/env node
/**
 * Cadh liveness monitor: samples the four stack processes on an interval and
 * appends JSON lines to <runtime>/logs/monitor.jsonl.
 *
 * Events:
 * - monitor_start / monitor_stop  lifecycle of this monitor itself
 * - sample                        {component, pid, alive, http} per interval
 * - exit_detected                 alive->dead transition, with the last lines
 *                                 of the component's .out.log so a silent
 *                                 death ("LLM 没响应") explains itself.
 *
 * Config (env): CADH_RUNTIME_DIR, CADH_MONITOR_INTERVAL (seconds, default 45,
 * min 5), CADH_MONITOR_TAIL (default 20 lines), CADH_BRIDGE_PORT, CADH_UI_PORT.
 * Started/stopped by desktop/scripts/dev.sh; safe to run standalone.
 */

import fs from "node:fs";
import http from "node:http";
import path from "node:path";

const RUNTIME_DIR = process.env.CADH_RUNTIME_DIR
  || process.env.CDM_IR_RUNTIME_DIR
  || process.env.CDM_DESKTOP_RUNTIME_DIR
  || ".runtime";
const LOGS_DIR = path.join(RUNTIME_DIR, "logs");
const MONITOR_FILE = path.join(LOGS_DIR, "monitor.jsonl");
const INTERVAL_MS = Math.max(5, parseInt(process.env.CADH_MONITOR_INTERVAL || "45", 10) || 45) * 1000;
const TAIL_LINES = Math.max(1, parseInt(process.env.CADH_MONITOR_TAIL || "20", 10) || 20);
const ROTATE_BYTES = 5 * 1024 * 1024;

const COMPONENTS = [
  {
    name: "bridge",
    pidFiles: ["dev-bridge.pid"],
    pidJson: { file: "desktop-bridge.json", key: "pid" },
    out: "bridge.out.log",
    httpUrl: () => {
      const fromJson = readJson(path.join(RUNTIME_DIR, "desktop-bridge.json"));
      const origin = fromJson?.origin
        || `http://127.0.0.1:${process.env.CADH_BRIDGE_PORT || "18765"}`;
      return `${String(origin).replace(/\/$/, "")}/health`;
    },
  },
  {
    name: "dsh",
    pidFiles: ["dev-dsh.pid"],
    pidJson: { file: "dsh-host.json", key: "pid" },
    out: "dsh.out.log",
    httpUrl: null,
  },
  {
    name: "vite",
    pidFiles: ["dev-vite.pid"],
    pidJson: null,
    out: "vite.out.log",
    httpUrl: () => `http://127.0.0.1:${process.env.CADH_UI_PORT || "5173"}/`,
  },
  {
    name: "electron",
    pidFiles: ["dev-electron.pid"],
    pidJson: null,
    out: "electron.out.log",
    httpUrl: null,
  },
];

function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return null;
  }
}

function resolvePid(component) {
  for (const name of component.pidFiles) {
    try {
      const raw = fs.readFileSync(path.join(RUNTIME_DIR, name), "utf8").trim();
      const pid = parseInt(raw, 10);
      if (Number.isInteger(pid) && pid > 0) return pid;
    } catch {
      /* pid file absent */
    }
  }
  if (component.pidJson) {
    const json = readJson(path.join(RUNTIME_DIR, component.pidJson.file));
    const pid = parseInt(json?.[component.pidJson.key], 10);
    if (Number.isInteger(pid) && pid > 0) return pid;
  }
  return null;
}

function pidAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    // EPERM means the pid exists but belongs to another user.
    return error.code === "EPERM";
  }
}

function httpProbe(url, timeoutMs = 3000) {
  return new Promise((resolve) => {
    const request = http.get(url, { timeout: timeoutMs }, (response) => {
      response.resume();
      resolve(response.statusCode && response.statusCode < 500 ? "ok" : "down");
    });
    request.on("timeout", () => {
      request.destroy();
      resolve("down");
    });
    request.on("error", () => resolve("down"));
  });
}

function tailFile(file, count) {
  try {
    const stat = fs.statSync(file);
    const readFrom = Math.max(0, stat.size - 64 * 1024);
    const fd = fs.openSync(file, "r");
    const buffer = Buffer.alloc(stat.size - readFrom);
    fs.readSync(fd, buffer, 0, buffer.length, readFrom);
    fs.closeSync(fd);
    const lines = buffer.toString("utf8").split(/\r?\n/).filter((line) => line.length);
    return lines.slice(-count);
  } catch {
    return [];
  }
}

function writeLine(record) {
  try {
    fs.mkdirSync(LOGS_DIR, { recursive: true });
    try {
      if (fs.statSync(MONITOR_FILE).size > ROTATE_BYTES) {
        fs.renameSync(MONITOR_FILE, `${MONITOR_FILE}.1`);
      }
    } catch {
      /* first write */
    }
    fs.appendFileSync(
      MONITOR_FILE,
      `${JSON.stringify({ ts: new Date().toISOString(), ...record })}\n`,
    );
  } catch {
    /* monitoring must never take the stack down */
  }
}

const lastAlive = new Map();

async function sampleOnce() {
  for (const component of COMPONENTS) {
    const pid = resolvePid(component);
    const alive = pid !== null ? pidAlive(pid) : null;
    let httpState = null;
    if (alive && component.httpUrl) {
      httpState = await httpProbe(component.httpUrl());
    }
    writeLine({ event: "sample", component: component.name, pid, alive, http: httpState });
    const previous = lastAlive.get(component.name);
    if (previous === true && alive === false) {
      writeLine({
        event: "exit_detected",
        component: component.name,
        pid,
        last_output: tailFile(path.join(LOGS_DIR, component.out), TAIL_LINES),
      });
    }
    if (alive !== null) lastAlive.set(component.name, alive);
  }
}

writeLine({
  event: "monitor_start",
  pid: process.pid,
  interval_s: INTERVAL_MS / 1000,
  components: COMPONENTS.map((component) => component.name),
});

let stopped = false;
function stop() {
  if (stopped) return;
  stopped = true;
  writeLine({ event: "monitor_stop", pid: process.pid });
  process.exit(0);
}
process.on("SIGTERM", stop);
process.on("SIGINT", stop);

await sampleOnce();
setInterval(() => {
  void sampleOnce();
}, INTERVAL_MS);
