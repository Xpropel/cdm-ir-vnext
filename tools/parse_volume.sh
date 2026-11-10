#!/bin/bash
# Parse one DWG to LibreDWG export + CAD-IR. Safe to re-run.
# Usage: parse_volume.sh <dwg-path> <output-stem>
# Env (all optional): CDM_IR_LIBREDWG_ROOT, DWGREAD, PYTHON
set -euo pipefail
PYTHON="${PYTHON:-python}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
RESULT="${CDM_IR_LIBREDWG_ROOT:-$PROJECT_ROOT/.parse/result-libre}"
DWGREAD="${DWGREAD:-$PROJECT_ROOT/.runtime/libredwg/install/bin/dwgread}"
DWG="${1:?dwg path}"
STEM="${2:?output stem}"
case "$STEM" in
  ""|"."|".."|*/*) echo "output stem must be one path segment: $STEM" >&2; exit 2 ;;
esac
EXPORT="$RESULT/$STEM"
IR="$RESULT/${STEM}-cad-ir"
mkdir -p "$RESULT"
printf 'LibreDWG parse started: %s (%s)\n' "$STEM" "$(date)"
if [ ! -f "$EXPORT/export_state.json" ]; then
  if [ -e "$EXPORT" ]; then
    echo "incomplete export already exists; move it explicitly before retrying: $EXPORT" >&2
    exit 2
  fi
  cd "$PROJECT_ROOT"
  "$PYTHON" -m libredwg_parser parse "$DWG" --output "$EXPORT" --dwgread "$DWGREAD"
fi
if [ ! -f "$IR/manifest.json" ]; then
  if [ -e "$IR" ]; then
    echo "incomplete CAD-IR already exists; move it explicitly before retrying: $IR" >&2
    exit 2
  fi
  cd "$PROJECT_ROOT"
  "$PYTHON" -m libredwg_parser build-ir "$EXPORT" --output "$IR"
fi
printf 'LibreDWG parse completed: %s (%s)\n' "$STEM" "$(date)"
