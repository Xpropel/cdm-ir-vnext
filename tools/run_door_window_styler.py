"""显式入口：只处理 --root，不进默认 EXTRACTORS。"""

from __future__ import annotations

import sys
from pathlib import Path

COMPILER_ROOT = Path(__file__).resolve().parents[1]
if str(COMPILER_ROOT) not in sys.path:
    sys.path.insert(0, str(COMPILER_ROOT))

from cdm_ir.disciplines.architecture.extractors.door_window_styler import main

if __name__ == "__main__":
    raise SystemExit(main())
