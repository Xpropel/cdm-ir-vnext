"""Provider-neutral structured model gateway; CLI details stay in adapters."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass
from enum import Enum
from threading import Event
from typing import Protocol

from jsonschema import Draft202012Validator

from .contracts import ModelRequest, ModelResponse, reject_hidden_reasoning, reject_media


class ModelErrorCategory(str, Enum):
    CANCELLED = "cancelled"
    AUTHENTICATION = "authentication"
    RATE_LIMIT = "rate_limit"
    TIMEOUT = "timeout"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    INVALID_RESPONSE = "invalid_response"


class ModelGatewayError(RuntimeError):
    def __init__(
        self,
        category: ModelErrorCategory,
        message: str,
        *,
        retryable: bool = False,
        provider_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.retryable = retryable
        self.provider_code = provider_code


class CancellationToken:
    def __init__(self) -> None:
        self._event = Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise ModelGatewayError(ModelErrorCategory.CANCELLED, "model request cancelled")


class ProviderAdapter(Protocol):
    """A Cursor/Codex/API adapter implements this without leaking its transport."""

    @property
    def provider_id(self) -> str: ...

    def invoke(
        self, request: ModelRequest, cancellation: CancellationToken
    ) -> ModelResponse: ...


class ModelGateway:
    def __init__(self, adapter: ProviderAdapter) -> None:
        self.adapter = adapter

    def complete(
        self, request: ModelRequest, cancellation: CancellationToken | None = None
    ) -> ModelResponse:
        token = cancellation or CancellationToken()
        token.raise_if_cancelled()
        if request.config.provider != self.adapter.provider_id:
            raise ModelGatewayError(
                ModelErrorCategory.PROVIDER_UNAVAILABLE,
                f"provider {request.config.provider!r} is not configured",
            )
        reject_media(request.to_dict())
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cdm-model-gateway")
        try:
            future = pool.submit(self.adapter.invoke, request, token)
            response = future.result(timeout=request.config.timeout_seconds)
        except FutureTimeout as error:
            token.cancel()
            future.cancel()
            raise ModelGatewayError(
                ModelErrorCategory.TIMEOUT,
                f"provider exceeded {request.config.timeout_seconds} seconds",
                retryable=True,
            ) from error
        except ModelGatewayError:
            raise
        except TimeoutError as error:
            raise ModelGatewayError(
                ModelErrorCategory.TIMEOUT, str(error), retryable=True
            ) from error
        except Exception as error:
            raise ModelGatewayError(
                ModelErrorCategory.PROVIDER_UNAVAILABLE,
                str(error),
                retryable=True,
            ) from error
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        token.raise_if_cancelled()
        if response.request_id != request.request_id:
            raise ModelGatewayError(
                ModelErrorCategory.INVALID_RESPONSE,
                "provider response request_id does not match request",
            )
        try:
            reject_media(response.to_dict())
            reject_hidden_reasoning(response.to_dict())
            if not response.tool_calls:
                Draft202012Validator(request.response_schema).validate(
                    dict(response.structured_output)
                )
        except ValueError as error:
            raise ModelGatewayError(
                ModelErrorCategory.INVALID_RESPONSE, str(error)
            ) from error
        except Exception as error:
            if error.__class__.__module__.startswith("jsonschema"):
                raise ModelGatewayError(
                    ModelErrorCategory.INVALID_RESPONSE,
                    f"structured output failed response schema: {error.message}",
                ) from error
            raise
        return response


@dataclass(slots=True)
class FakeProviderAdapter:
    """Deterministic adapter for Harness tests and offline integration wiring."""

    responses: list[ModelResponse]
    provider_id: str = "fake"

    def invoke(
        self, request: ModelRequest, cancellation: CancellationToken
    ) -> ModelResponse:
        cancellation.raise_if_cancelled()
        if not self.responses:
            raise ModelGatewayError(
                ModelErrorCategory.PROVIDER_UNAVAILABLE,
                "fake provider has no queued response",
            )
        response = self.responses.pop(0)
        if response.request_id == "AUTO":
            return ModelResponse(
                request_id=request.request_id,
                structured_output=response.structured_output,
                tool_calls=response.tool_calls,
                usage=response.usage,
                finish_reason=response.finish_reason,
                provider_response_id=response.provider_response_id,
            )
        return response
