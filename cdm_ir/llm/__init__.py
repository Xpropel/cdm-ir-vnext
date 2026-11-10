"""LLM access used by CDM-IR semantic modules."""

from .cache import LLMCache
from .errors import LLMProviderError
from .provider import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    ask_llm,
)
from .settings import LLMSettings, resolve_llm_settings
from .task_runner import (
    LLMTaskRunner,
    SampleOutcome,
    TaskBatch,
    build_prompt_envelope,
    closed_evidence_refs,
    enum_supported,
    make_batches,
    merge_attempt_maps,
    standard_llm_meta,
)
from .title_block import organize_title_block_text

__all__ = [
    "LLMCache",
    "LLMProvider",
    "LLMProviderError",
    "LLMRequest",
    "LLMResponse",
    "LLMSettings",
    "LLMTaskRunner",
    "SampleOutcome",
    "TaskBatch",
    "ask_llm",
    "build_prompt_envelope",
    "closed_evidence_refs",
    "enum_supported",
    "make_batches",
    "merge_attempt_maps",
    "organize_title_block_text",
    "resolve_llm_settings",
    "standard_llm_meta",
]
