#!/bin/bash
# Parse every test DWG under 1-architecture / 1-structure into the LibreDWG result dir.
# Usage: parse_all_test_drawings.sh [drawings-root]
# Env: CDM_IR_DRAWINGS_ROOT, plus optional parse_volume.sh envs
# Example (Y-7): CDM_IR_DRAWINGS_ROOT=/path/to/cad-ir-refactor bash tools/parse_all_test_drawings.sh
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="${1:-${CDM_IR_DRAWINGS_ROOT:?pass drawings root or set CDM_IR_DRAWINGS_ROOT}}"

stem_of() {
  local base
  base="$(basename "$1" .dwg)"
  echo "${base%-test}"
}

for dwg in "$ROOT/1-architecture"/*.dwg "$ROOT/1-structure"/*.dwg; do
  stem="$(stem_of "$dwg")"
  echo "======== LIBRE $stem ========"
  bash "$SCRIPT_DIR/parse_volume.sh" "$dwg" "$stem"
done
