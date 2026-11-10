#!/usr/bin/env bash
# 本地启动 Cadh（在提交包快照上补齐后可直接运行）。
# 用法：./run-local.sh [dev|status|stop]
set -euo pipefail
cd "$(dirname "$0")"
# 本会话环境里带着 DSH/Electron 的变量，会污染 CAD 智能体底座，先清掉
unset DSH_HOME DSH_PROFILE DSH_PROFILE_DIR ELECTRON_RUN_AS_NODE 2>/dev/null || true
export CADH_AGENT_HOME="${CADH_AGENT_HOME:-$HOME/.cdm-ir/dsh}"
export CADH_PYTHON="${CADH_PYTHON:-$PWD/.venv/bin/python}"
exec ./cadh "${1:-dev}"
