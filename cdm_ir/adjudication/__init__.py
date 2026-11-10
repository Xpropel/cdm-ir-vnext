"""LLM 闭集裁决（战役三⑪）。"""

from .applicator import APPLY_ENABLED, apply_verdict, apply_verdicts
from .cases import generate_project_cases, load_cases
from .fingerprint import case_fingerprint
from .unit import run_llm_adjudication

__all__ = [
    "APPLY_ENABLED",
    "apply_verdict",
    "apply_verdicts",
    "case_fingerprint",
    "generate_project_cases",
    "load_cases",
    "run_llm_adjudication",
]
