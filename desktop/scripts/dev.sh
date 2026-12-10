#!/usr/bin/env bash
# Cadh orchestrator: drawing service + agent kernel + Vite (dev) + Electron.
# User-facing entry is repo-root ./cadh (dev | stop | status).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

# First set CADH_* wins; legacy names still work.
pick_env() {
  local def="${@: -1}"
  local name
  for name in "${@:1:$#-1}"; do
    if [[ -n "${!name:-}" ]]; then
      printf '%s\n' "${!name}"
      return
    fi
  done
  printf '%s\n' "$def"
}

MODE="dev"
KEEP_BRIDGE=0
VITE_PORT="$(pick_env CADH_UI_PORT CADH_VITE_PORT CDM_VITE_PORT VITE_PORT 5173)"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --keep-bridge) KEEP_BRIDGE=1 ;;
    --stop|--cadh-stop) MODE="stop" ;;
    --status|--cadh-status) MODE="status" ;;
    --port)
      if [[ $# -lt 2 || "$2" == --* ]]; then
        echo "[dev.sh] --port requires a number" >&2
        exit 1
      fi
      VITE_PORT="$2"
      shift
      ;;
    --port=*) VITE_PORT="${1#--port=}" ;;
  esac
  shift
done

# Bridge writes CDM_DESKTOP_RUNTIME_DIR; start-host.mjs writes CDM_IR_RUNTIME_DIR.
if [[ -n "${CADH_RUNTIME_DIR:-}" && -z "${CDM_IR_RUNTIME_DIR:-}" ]]; then
  export CDM_IR_RUNTIME_DIR="$CADH_RUNTIME_DIR"
fi
if [[ -n "${CDM_IR_RUNTIME_DIR:-}" && -z "${CDM_DESKTOP_RUNTIME_DIR:-}" ]]; then
  export CDM_DESKTOP_RUNTIME_DIR="$CDM_IR_RUNTIME_DIR"
elif [[ -n "${CDM_DESKTOP_RUNTIME_DIR:-}" && -z "${CDM_IR_RUNTIME_DIR:-}" ]]; then
  export CDM_IR_RUNTIME_DIR="$CDM_DESKTOP_RUNTIME_DIR"
fi
RUNTIME_DIR="${CDM_IR_RUNTIME_DIR:-${CDM_DESKTOP_RUNTIME_DIR:-$ROOT/.runtime}}"
export CADH_RUNTIME_DIR="${CADH_RUNTIME_DIR:-$RUNTIME_DIR}"
mkdir -p "$RUNTIME_DIR"

# Every process tees into .runtime/logs/<name>.out.log; launcher.log records
# start/exit events with codes so a silent stack death stays diagnosable.
LOGS_DIR="$RUNTIME_DIR/logs"
mkdir -p "$LOGS_DIR"

launcher_log() {
  printf '%s [launcher] %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$*" >> "$LOGS_DIR/launcher.log"
}

PID_DIR="$RUNTIME_DIR"
BRIDGE_PID=""
BRIDGE_OWNED=0
BRIDGE_PID_FILE="$PID_DIR/dev-bridge.pid"
DSH_PID=""
DSH_OWNED=0
DSH_PID_FILE="$PID_DIR/dev-dsh.pid"
VITE_PID=""
VITE_PID_FILE="$PID_DIR/dev-vite.pid"
ELECTRON_PID=""
ELECTRON_PID_FILE="$PID_DIR/dev-electron.pid"
LAUNCHER_PID_FILE="$PID_DIR/dev-launcher.pid"
MONITOR_PID=""
CLEANED=0
export CDM_DESKTOP_BRIDGE_PORT="$(pick_env CADH_BRIDGE_PORT CDM_DESKTOP_BRIDGE_PORT 18765)"
export DSH_HOST_PORT="$(pick_env CADH_AGENT_PORT DSH_HOST_PORT 13080)"
export DSH_HOME="$(pick_env CADH_AGENT_HOME DSH_HOME "${CDM_IR_HOME:-$HOME/.cdm-ir}/dsh")"
export CADH_BRIDGE_PORT="$CDM_DESKTOP_BRIDGE_PORT"
export CADH_AGENT_PORT="$DSH_HOST_PORT"
export CADH_AGENT_HOME="$DSH_HOME"
export CADH_UI_PORT="$VITE_PORT"
export CDM_VITE_PORT="$VITE_PORT"
# Dev-mode test API (/api/v1/dev/*): on by default here, packaged builds
# never set it so those routes stay 404. Export 0 to opt out.
export CADH_DEV_API="${CADH_DEV_API:-1}"
# Background project prewarm at bridge boot: loading a real project runtime
# takes tens of seconds, so warm it before the first chat message needs it.
export CADH_PREWARM="${CADH_PREWARM:-1}"
# Model assist (assist.resolve and the prewarm's background jobs): a project
# still runs it only when its settings/project.json turns it on. Export 0 to opt out.
export CDM_IR_ASSIST="${CDM_IR_ASSIST:-1}"

# 2026-11-25：工具内部的大模型调用统一走百炼的 DeepSeek V4.1 Flash。
# 端点与密钥在 ~/.cdm-ir/endpoints.json / credentials.json（DEEPSEEK_BASE_URL 指向 DashScope）。
export CDM_IR_LLM_BACKEND="${CDM_IR_LLM_BACKEND:-deepseek}"
export CDM_IR_LLM_MODEL="${CDM_IR_LLM_MODEL:-deepseek-flash}"

resolve_py() {
  if [[ -n "${CADH_PYTHON:-}" ]]; then
    printf '%s\n' "$CADH_PYTHON"
    return
  fi
  if [[ -n "${CDM_DESKTOP_PYTHON:-}" ]]; then
    printf '%s\n' "$CDM_DESKTOP_PYTHON"
    return
  fi
  if [[ -n "${VIRTUAL_ENV:-}" && -x "${VIRTUAL_ENV}/bin/python" ]]; then
    printf '%s\n' "${VIRTUAL_ENV}/bin/python"
    return
  fi
  if [[ -x /opt/anaconda3/bin/python3 ]]; then
    printf '%s\n' /opt/anaconda3/bin/python3
    return
  fi
  printf '%s\n' python3
}

bridge_origin() {
  node -e '
    const fs = require("fs");
    const path = require("path");
    const dir = process.env.CDM_DESKTOP_RUNTIME_DIR || process.env.CDM_IR_RUNTIME_DIR || ".runtime";
    const p = path.join(dir, "desktop-bridge.json");
    try {
      const j = JSON.parse(fs.readFileSync(p, "utf8"));
      if (j.origin) { process.stdout.write(String(j.origin).replace(/\/$/, "")); process.exit(0); }
      if (j.port) { process.stdout.write("http://127.0.0.1:" + j.port); process.exit(0); }
    } catch {}
    const port = process.env.CDM_DESKTOP_BRIDGE_PORT || "18765";
    process.stdout.write("http://127.0.0.1:" + port);
  '
}

dsh_origin() {
  node -e '
    const fs = require("fs");
    const path = require("path");
    const dir = process.env.CDM_IR_RUNTIME_DIR || process.env.CDM_DESKTOP_RUNTIME_DIR || ".runtime";
    const p = path.join(dir, "dsh-host.json");
    try {
      const j = JSON.parse(fs.readFileSync(p, "utf8"));
      if (j.origin) { process.stdout.write(String(j.origin).replace(/\/$/, "")); process.exit(0); }
      if (j.port) { process.stdout.write("http://127.0.0.1:" + j.port); process.exit(0); }
    } catch {}
    process.stdout.write("http://127.0.0.1:" + (process.env.DSH_HOST_PORT || "13080"));
  '
}

dsh_json_pid() {
  node -e '
    const fs = require("fs");
    const path = require("path");
    const dir = process.env.CDM_IR_RUNTIME_DIR || process.env.CDM_DESKTOP_RUNTIME_DIR || ".runtime";
    const p = path.join(dir, "dsh-host.json");
    try {
      const j = JSON.parse(fs.readFileSync(p, "utf8"));
      const pid = parseInt(j.pid, 10);
      if (Number.isInteger(pid) && pid > 0) { process.stdout.write(String(pid)); process.exit(0); }
    } catch {}
  '
}

dsh_profile() {
  if [[ -d "$ROOT/desktop/dsh/profile/cdm-drawing" ]]; then
    printf '%s\n' "cdm-drawing"
    return
  fi
  printf '%s\n' "web"
}

resolve_dsh_cmd() {
  if [[ -n "${CDM_DSH_ENTRY:-}" && -e "${CDM_DSH_ENTRY}" ]]; then
    printf '%s\n' "${CDM_DSH_ENTRY}"
    return 0
  fi
  if [[ -f "$ROOT/desktop/dsh/scripts/start-host.mjs" ]]; then
    printf '%s\n' "$ROOT/desktop/dsh/scripts/start-host.mjs"
    return 0
  fi
  if [[ -x "$ROOT/desktop/dsh/scripts/start.sh" ]]; then
    printf '%s\n' "$ROOT/desktop/dsh/scripts/start.sh"
    return 0
  fi
  if [[ -f "$ROOT/desktop/dsh/package.json" ]]; then
    printf '%s\n' "pnpm"
    return 0
  fi
  return 1
}

is_start_host_entry() {
  [[ "$(basename -- "${1:-}")" == "start-host.mjs" ]]
}

write_dsh_host() {
  local pid="${1:-}"
  node -e '
    const fs = require("fs");
    const path = require("path");
    const dir = process.env.CDM_IR_RUNTIME_DIR || process.env.CDM_DESKTOP_RUNTIME_DIR || ".runtime";
    const port = parseInt(process.env.DSH_HOST_PORT || "13080", 10);
    const payload = {
      host: "127.0.0.1",
      port,
      origin: "http://127.0.0.1:" + port,
    };
    if (process.argv[1]) payload.pid = parseInt(process.argv[1], 10);
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, "dsh-host.json"), JSON.stringify(payload, null, 2) + "\n");
  ' "${pid}"
}

adopt_dsh_pid() {
  local pid
  pid="$(dsh_json_pid || true)"
  if [[ -n "${pid}" ]] && kill -0 "${pid}" 2>/dev/null; then
    DSH_PID="${pid}"
    echo "${DSH_PID}" > "$DSH_PID_FILE"
    return 0
  fi
  return 1
}

dsh_health_ok() {
  local origin raw
  origin="$(dsh_origin)"
  # GET /health body is not readiness. True ready = host.describe && result.ok.
  raw="$(curl -fsS --max-time 3 -X POST "${origin}/api/host.describe" \
    -H "content-type: application/json" \
    -d '{"type":"client-request","rpcId":"dev-health","method":"host.describe","payload":{}}' \
    2>/dev/null || true)"
  [[ -z "${raw}" ]] && return 1
  node -e '
    let payload;
    try { payload = JSON.parse(process.argv[1]); } catch { process.exit(1); }
    const result = payload && payload.result ? payload.result : payload;
    if (result && result.ok === true) process.exit(0);
    process.exit(1);
  ' "${raw}"
}

health_ok() {
  local origin raw
  origin="$(bridge_origin)"
  raw="$(curl -fsS --max-time 3 "${origin}/health" 2>/dev/null || true)"
  [[ -z "${raw}" ]] && return 1
  node -e '
    let payload;
    try { payload = JSON.parse(process.argv[1]); } catch { process.exit(1); }
    const result = payload && payload.result ? payload.result : {};
    const parts = String(result.version || "").split(".").map((p) => parseInt(p, 10) || 0);
    if (parts[0] < 1 || (parts[0] === 1 && parts[1] < 3)) process.exit(1);
    if (result.python === "mock") process.exit(1);
    process.exit(0);
  ' "${raw}"
}

stop_owned_dsh() {
  local entry="$ROOT/desktop/dsh/scripts/start-host.mjs"
  if [[ "${DSH_OWNED}" -eq 1 && -f "${entry}" ]]; then
    node "${entry}" --stop >/dev/null 2>&1 || true
    rm -f "$DSH_PID_FILE"
    return 0
  fi
  if [[ "${DSH_OWNED}" -eq 1 && -n "${DSH_PID}" ]]; then
    kill_pid_tree "${DSH_PID}"
    rm -f "$DSH_PID_FILE"
  fi
}

read_pid_file() {
  local file="$1"
  if [[ ! -f "$file" ]]; then
    return 0
  fi
  tr -d '[:space:]' < "$file" || true
}

kill_pid_tree() {
  local pid="${1:-}"
  if [[ ! "$pid" =~ ^[0-9]+$ ]]; then
    return 0
  fi
  if ! kill -0 "$pid" 2>/dev/null; then
    return 0
  fi
  local child
  for child in $(pgrep -P "$pid" 2>/dev/null || true); do
    kill_pid_tree "$child"
  done
  kill "$pid" 2>/dev/null || true
}

wait_pid_gone() {
  local pid="${1:-}"
  if [[ ! "$pid" =~ ^[0-9]+$ ]]; then
    return 0
  fi
  local deadline=$((SECONDS + 8))
  while (( SECONDS < deadline )); do
    if ! kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
    sleep 0.2
  done
  local child
  for child in $(pgrep -P "$pid" 2>/dev/null || true); do
    kill -KILL "$child" 2>/dev/null || true
  done
  kill -KILL "$pid" 2>/dev/null || true
}

stop_from_pid_file() {
  local file="$1"
  local pid
  pid="$(read_pid_file "$file")"
  if [[ -n "$pid" ]]; then
    kill_pid_tree "$pid"
    wait_pid_gone "$pid"
  fi
  rm -f "$file"
}

vite_ready() {
  curl -fsS --max-time 2 "http://127.0.0.1:${VITE_PORT}" >/dev/null 2>&1
}

electron_pid_alive() {
  local pid
  pid="$(read_pid_file "$ELECTRON_PID_FILE")"
  [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null
}

fmt_pid() {
  local pid="${1:-}"
  if [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
    printf '%s' "$pid"
  else
    printf '%s' "-"
  fi
}

status_line() {
  local name="$1"
  local health="$2"
  local port="$3"
  local pid="$4"
  local extra="${5:-}"
  if [[ -n "$extra" ]]; then
    printf '  %-12s %-5s :%-5s pid=%s  %s\n' "$name" "$health" "$port" "$(fmt_pid "$pid")" "$extra"
  else
    printf '  %-12s %-5s :%-5s pid=%s\n' "$name" "$health" "$port" "$(fmt_pid "$pid")"
  fi
}

cadh_status() {
  local bridge_pid sidecar_pid vite_pid electron_pid
  local bridge_health sidecar_health vite_health electron_health
  bridge_pid="$(read_pid_file "$BRIDGE_PID_FILE")"
  if [[ -z "$bridge_pid" ]]; then
    bridge_pid="$(node -e '
      const fs = require("fs");
      const path = require("path");
      const dir = process.env.CDM_DESKTOP_RUNTIME_DIR || process.env.CDM_IR_RUNTIME_DIR || ".runtime";
      try {
        const j = JSON.parse(fs.readFileSync(path.join(dir, "desktop-bridge.json"), "utf8"));
        if (j.pid) process.stdout.write(String(j.pid));
      } catch {}
    ' || true)"
  fi
  sidecar_pid="$(read_pid_file "$DSH_PID_FILE")"
  if [[ -z "$sidecar_pid" ]]; then
    sidecar_pid="$(dsh_json_pid || true)"
  fi
  vite_pid="$(read_pid_file "$VITE_PID_FILE")"
  electron_pid="$(read_pid_file "$ELECTRON_PID_FILE")"
  if health_ok; then bridge_health=ok; else bridge_health=down; fi
  if dsh_health_ok; then sidecar_health=ok; else sidecar_health=down; fi
  if vite_ready; then vite_health=ok; else vite_health=down; fi
  if electron_pid_alive; then electron_health=ok; else electron_health=down; fi
  echo "Cadh 状态"
  echo "  运行时       ${RUNTIME_DIR}"
  status_line "图纸服务" "$bridge_health" "${CADH_BRIDGE_PORT}" "$bridge_pid" "$(bridge_origin)"
  status_line "对话内核" "$sidecar_health" "${CADH_AGENT_PORT}" "$sidecar_pid" "$(dsh_origin)"
  status_line "界面热更" "$vite_health" "${CADH_UI_PORT}" "$vite_pid" "http://127.0.0.1:${VITE_PORT}（仅开发）"
  printf '  %-12s %-5s pid=%s\n' "桌面窗口" "$electron_health" "$(fmt_pid "$electron_pid")"
}

stop_owned_from_disk() {
  stop_from_pid_file "$ELECTRON_PID_FILE"
  stop_from_pid_file "$VITE_PID_FILE"
  if [[ -f "$DSH_PID_FILE" ]]; then
    local entry="$ROOT/desktop/dsh/scripts/start-host.mjs"
    if [[ -f "$entry" ]]; then
      node "${entry}" --stop >/dev/null 2>&1 || true
      rm -f "$DSH_PID_FILE"
    else
      stop_from_pid_file "$DSH_PID_FILE"
    fi
  fi
  stop_from_pid_file "$BRIDGE_PID_FILE"
  rm -f "$LAUNCHER_PID_FILE"
}

cadh_stop() {
  local launcher
  launcher="$(read_pid_file "$LAUNCHER_PID_FILE")"
  launcher_log "stop requested (target launcher pid=${launcher:--})"
  if [[ "$launcher" =~ ^[0-9]+$ ]] && kill -0 "$launcher" 2>/dev/null; then
    echo "[cadh] stopping launcher pid=${launcher} (owned processes only)"
    kill -TERM "$launcher" 2>/dev/null || true
    local deadline=$((SECONDS + 15))
    while (( SECONDS < deadline )); do
      if ! kill -0 "$launcher" 2>/dev/null; then
        echo "[cadh] launcher exited"
        launcher_log "stop complete: launcher pid=${launcher} exited"
        return 0
      fi
      sleep 0.3
    done
    echo "[cadh] launcher still alive after 15s; killing recorded pids" >&2
    launcher_log "stop escalation: launcher pid=${launcher} still alive after 15s, SIGKILL"
    kill -KILL "$launcher" 2>/dev/null || true
  fi
  stop_owned_from_disk
  echo "[cadh] stop complete"
  launcher_log "stop complete (recorded pids cleaned)"
}

cleanup() {
  if [[ "${CLEANED}" -eq 1 ]]; then
    return
  fi
  CLEANED=1
  launcher_log "cleanup begin (electron=${ELECTRON_PID:--} vite=${VITE_PID:--} bridge=${BRIDGE_PID:--} dsh=${DSH_PID:--})"
  if [[ -n "${MONITOR_PID}" ]]; then
    kill "${MONITOR_PID}" 2>/dev/null || true
    MONITOR_PID=""
  fi
  if [[ -n "${ELECTRON_PID}" ]]; then
    kill_pid_tree "${ELECTRON_PID}"
    wait_pid_gone "${ELECTRON_PID}"
    rm -f "$ELECTRON_PID_FILE"
  fi
  if [[ -n "${VITE_PID}" ]]; then
    kill_pid_tree "${VITE_PID}"
    wait_pid_gone "${VITE_PID}"
    rm -f "$VITE_PID_FILE"
  fi
  if [[ "$KEEP_BRIDGE" -eq 0 && "${BRIDGE_OWNED}" -eq 1 && -n "${BRIDGE_PID}" ]]; then
    kill_pid_tree "${BRIDGE_PID}"
    wait_pid_gone "${BRIDGE_PID}"
    rm -f "$BRIDGE_PID_FILE"
  fi
  stop_owned_dsh
  rm -f "$LAUNCHER_PID_FILE"
  launcher_log "cleanup done"
}

on_exit() {
  local code=$?
  launcher_log "launcher exiting code=${code} pid=$$"
  cleanup
}

if [[ "$MODE" == "status" ]]; then
  cadh_status
  exit 0
fi
if [[ "$MODE" == "stop" ]]; then
  cadh_stop
  exit 0
fi

echo $$ > "$LAUNCHER_PID_FILE"
trap on_exit EXIT
trap 'exit 0' INT TERM HUP
launcher_log "launcher start pid=$$ bridge_port=${CADH_BRIDGE_PORT} agent_port=${CADH_AGENT_PORT} ui_port=${CADH_UI_PORT} runtime=${RUNTIME_DIR}"

PY="$(resolve_py)"
if ! "$PY" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
  echo "[dev.sh] CADH_PYTHON must be >= 3.10 (got ${PY})" >&2
  exit 1
fi
if ! "$PY" -c 'import cdm_ir.vnext.server' 2>/dev/null; then
  echo "[dev.sh] ${PY} 无法 import cdm_ir.vnext.server。请在仓库根安装本项目依赖，或设置 CADH_PYTHON。" >&2
  exit 1
fi

if [[ "$KEEP_BRIDGE" -eq 1 ]]; then
  echo "[dev.sh] --keep-bridge: not starting or killing drawing ($(bridge_origin))"
  launcher_log "bridge keep-bridge: reuse $(bridge_origin) without ownership"
elif health_ok; then
  echo "[dev.sh] reusing healthy drawing at $(bridge_origin)"
  launcher_log "bridge reused healthy at $(bridge_origin)"
else
  echo "[dev.sh] starting drawing: ${PY} -m cdm_ir.vnext.server"
  "$PY" -m cdm_ir.vnext.server > >(tee -a "$LOGS_DIR/bridge.out.log") 2>&1 &
  BRIDGE_PID=$!
  BRIDGE_OWNED=1
  echo "${BRIDGE_PID}" > "$BRIDGE_PID_FILE"
  launcher_log "bridge started pid=${BRIDGE_PID} cmd='${PY} -m cdm_ir.vnext.server'"
  for i in 1 2 3 4 5 6 7 8; do
    echo "[dev.sh] health poll ${i}/8 (slice <=15s)"
    slice_end=$((SECONDS + 15))
    while (( SECONDS < slice_end )); do
      if health_ok; then
        echo "[dev.sh] drawing healthy at $(bridge_origin)"
        launcher_log "bridge healthy at $(bridge_origin)"
        break 2
      fi
      sleep 1
    done
  done
  if ! health_ok; then
    echo "[dev.sh] warning: drawing not healthy; Vite/Electron will still start" >&2
    launcher_log "warning: bridge not healthy after polling"
  fi
fi

# cad-tools registers from this dump whenever the live catalog is unreachable,
# so a stale one silently drops capabilities added to Python since the export.
refresh_capabilities_dump() {
  local exporter="$ROOT/desktop/dsh/scripts/export-capabilities-dump.py"
  local out
  [[ -f "$exporter" ]] || return 0
  if [[ "${CADH_SKIP_DUMP_CHECK:-0}" == "1" ]]; then
    launcher_log "capabilities dump check skipped (CADH_SKIP_DUMP_CHECK=1)"
    return 0
  fi
  if out="$("$PY" "$exporter" --check 2>&1)"; then
    launcher_log "capabilities dump current: ${out//$'\n'/ | }"
    return 0
  fi
  if ! grep -q '^stale: ' <<<"$out"; then
    echo "[dev.sh] warning: capabilities dump check failed; the agent may register from an outdated dump" >&2
    launcher_log "warning: capabilities dump check failed: ${out//$'\n'/ | }"
    return 0
  fi
  echo "[dev.sh] capabilities dump is stale; regenerating from the Python catalog"
  if out="$("$PY" "$exporter" 2>&1)"; then
    echo "[dev.sh] ${out}"
    launcher_log "capabilities dump regenerated: ${out//$'\n'/ | }"
  else
    echo "[dev.sh] warning: capabilities dump regeneration failed; the agent may register from an outdated dump" >&2
    launcher_log "warning: capabilities dump regeneration failed: ${out//$'\n'/ | }"
  fi
}

# A reused agent keeps the CAD tools and persona it registered at boot.
# ./cadh stop leaves an agent this launcher did not start running, so the
# reliable restart is start-host.mjs --stop.
check_agent_registration() {
  local entry="$ROOT/desktop/dsh/scripts/start-host.mjs"
  local out
  [[ -f "$entry" ]] || return 0
  if out="$(node "$entry" --check-registration 2>&1)"; then
    launcher_log "dsh registration: ${out}"
    return 0
  fi
  if [[ "${CADH_AGENT_RESTART_STALE:-0}" == "1" ]]; then
    echo "[dev.sh] ${out}; restarting it (CADH_AGENT_RESTART_STALE=1)"
    launcher_log "dsh stale, restarting: ${out}"
    node "$entry" --stop >/dev/null 2>&1 || true
    return 0
  fi
  echo "[dev.sh] warning: ${out}" >&2
  echo "[dev.sh]   restart: node desktop/dsh/scripts/start-host.mjs --stop && ./cadh   (or CADH_AGENT_RESTART_STALE=1 ./cadh)" >&2
  launcher_log "warning: dsh stale, reused anyway: ${out}"
}

refresh_capabilities_dump
if dsh_health_ok; then
  check_agent_registration
fi

if dsh_health_ok; then
  echo "[dev.sh] reusing healthy Cadh agent at $(dsh_origin)"
  launcher_log "dsh reused healthy at $(dsh_origin)"
elif resolve_dsh_cmd >/dev/null; then
  DSH_CMD="$(resolve_dsh_cmd)"
  PROFILE="$(dsh_profile)"
  export DSH_HOME
  export DSH_HOST_PORT
  echo "[dev.sh] starting Cadh agent profile=${PROFILE} port=${CADH_AGENT_PORT} home=${CADH_AGENT_HOME}"
  launcher_log "dsh starting profile=${PROFILE} port=${CADH_AGENT_PORT} entry=${DSH_CMD}"
  # start-host.mjs owns .runtime/dsh-host.json (reuse / stop / daemon pid).
  # Do not write a wrapper pid into that file — stop() would SIGTERM ourselves.
  if is_start_host_entry "${DSH_CMD}"; then
    set +e
    node "${DSH_CMD}" > >(tee -a "$LOGS_DIR/dsh.out.log") 2>&1 &
    set -e
    # Wrapper daemonizes and exits; health + json pid are the source of truth.
  elif [[ "${DSH_CMD}" == "pnpm" ]]; then
    set +e
    (cd "$ROOT/desktop/dsh" && pnpm exec dsh --profile "${PROFILE}" --host 127.0.0.1 --port "${DSH_HOST_PORT}") > >(tee -a "$LOGS_DIR/dsh.out.log") 2>&1 &
    DSH_PID=$!
    set -e
    echo "${DSH_PID}" > "$DSH_PID_FILE"
    write_dsh_host "${DSH_PID}"
    DSH_OWNED=1
  elif [[ "${DSH_CMD}" == *.sh ]]; then
    set +e
    "${DSH_CMD}" > >(tee -a "$LOGS_DIR/dsh.out.log") 2>&1 &
    DSH_PID=$!
    set -e
    echo "${DSH_PID}" > "$DSH_PID_FILE"
    write_dsh_host "${DSH_PID}"
    DSH_OWNED=1
  else
    set +e
    "${DSH_CMD}" --profile "${PROFILE}" --host 127.0.0.1 --port "${DSH_HOST_PORT}" > >(tee -a "$LOGS_DIR/dsh.out.log") 2>&1 &
    DSH_PID=$!
    set -e
    echo "${DSH_PID}" > "$DSH_PID_FILE"
    write_dsh_host "${DSH_PID}"
    DSH_OWNED=1
  fi
  if [[ -n "${DSH_PID}" ]]; then
    launcher_log "dsh started pid=${DSH_PID}"
  fi
  for i in 1 2 3 4; do
    echo "[dev.sh] dsh health poll ${i}/4 (slice <=15s)"
    slice_end=$((SECONDS + 15))
    while (( SECONDS < slice_end )); do
      if dsh_health_ok; then
        echo "[dev.sh] Cadh agent healthy at $(dsh_origin)"
        launcher_log "dsh healthy at $(dsh_origin)"
        if is_start_host_entry "${DSH_CMD}"; then
          if adopt_dsh_pid; then
            DSH_OWNED=1
          fi
        fi
        break 2
      fi
      sleep 1
    done
  done
  if ! dsh_health_ok; then
    echo "[dev.sh] warning: Cadh agent not healthy; chat session create will error until host.describe succeeds" >&2
    launcher_log "warning: dsh not healthy after polling"
    if is_start_host_entry "${DSH_CMD}" && adopt_dsh_pid; then
      DSH_OWNED=1
    fi
  fi
else
  echo "[dev.sh] agent entry missing under desktop/dsh/; chat session create will fail until the conversation kernel is running"
  launcher_log "warning: dsh entry missing under desktop/dsh/"
fi

export VITE_BRIDGE_ORIGIN="$(bridge_origin)"
export CDM_DESKTOP_REPO_ROOT="$ROOT"
echo "[dev.sh] VITE_BRIDGE_ORIGIN=${VITE_BRIDGE_ORIGIN}"
echo "[dev.sh] health drawing=$(health_ok && echo ok || echo down) agent=$(dsh_health_ok && echo ok || echo down) product=Cadh"

cd "$ROOT/desktop"
if [[ ! -d node_modules ]]; then
  echo "[dev.sh] pnpm install"
  pnpm install
fi

pnpm exec tsc -p tsconfig.electron.json

if vite_ready; then
  echo "[dev.sh] reusing Vite already serving http://127.0.0.1:${VITE_PORT}"
  launcher_log "vite reused on port=${VITE_PORT}"
else
  echo "[dev.sh] starting vite on 127.0.0.1:${VITE_PORT}"
  pnpm exec vite --config renderer/vite.config.ts --host 127.0.0.1 --port "${VITE_PORT}" > >(tee -a "$LOGS_DIR/vite.out.log") 2>&1 &
  VITE_PID=$!
  echo "${VITE_PID}" > "$VITE_PID_FILE"
  launcher_log "vite started pid=${VITE_PID} port=${VITE_PORT}"
fi

vite_ok=0
for i in 1 2 3 4; do
  echo "[dev.sh] vite poll ${i}/4"
  slice_end=$((SECONDS + 15))
  while (( SECONDS < slice_end )); do
    if vite_ready; then
      vite_ok=1
      break
    fi
    sleep 1
  done
  if (( vite_ok == 1 )); then
    break
  fi
done

if (( vite_ok == 0 )); then
  echo "[dev.sh] vite failed to become ready" >&2
  launcher_log "vite failed to become ready on port=${VITE_PORT}"
  exit 1
fi
launcher_log "vite ready on port=${VITE_PORT}"

# Liveness monitor: samples pid/http health into .runtime/logs/monitor.jsonl
# and records exit summaries when a component dies (see monitor.mjs).
node "$ROOT/desktop/scripts/monitor.mjs" >/dev/null 2>&1 &
MONITOR_PID=$!
launcher_log "monitor started pid=${MONITOR_PID} interval=${CADH_MONITOR_INTERVAL:-45}s"

export VITE_DEV_SERVER_URL="http://127.0.0.1:${VITE_PORT}"
echo "[dev.sh] launching electron against ${VITE_DEV_SERVER_URL} + ${VITE_BRIDGE_ORIGIN}"
set +e
pnpm exec electron . > >(tee -a "$LOGS_DIR/electron.out.log") 2>&1 &
ELECTRON_PID=$!
set -e
echo "${ELECTRON_PID}" > "$ELECTRON_PID_FILE"
launcher_log "electron started pid=${ELECTRON_PID}"
set +e
wait "${ELECTRON_PID}"
ELECTRON_EXIT=$?
set -e
launcher_log "electron exited code=${ELECTRON_EXIT} pid=${ELECTRON_PID} (window closed or crashed; launcher will clean up)"
ELECTRON_PID=""
rm -f "$ELECTRON_PID_FILE"
