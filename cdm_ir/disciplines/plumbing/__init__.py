"""给排水专业入口。规则由本包 rules/ 提供，观察由 candidates 收集。"""

from pathlib import Path

from cdm_ir.disciplines.plumbing.rules.pipe_run import RULE_ID as PIPE_RUN_RULE_ID
from cdm_ir.disciplines.plumbing.rules.pipe_run import identify_pipe_runs

DISCIPLINE_ID = "plumbing"
CODE_RULE_IDS = (PIPE_RUN_RULE_ID,)
REVIEW_CARD = Path(__file__).resolve().parent / "knowledge_cards" / "出版审查.md"

__all__ = [
    "CODE_RULE_IDS",
    "DISCIPLINE_ID",
    "REVIEW_CARD",
    "identify_pipe_runs",
]
