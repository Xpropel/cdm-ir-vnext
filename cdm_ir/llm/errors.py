"""Errors raised by the LLM provider and its backends."""


class LLMProviderError(RuntimeError):
    """Raised when a backend cannot return a usable final response."""
