"""Provider-neutral asynchronous stream contract for Elza Core v2."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..async_operations import AsyncCancellationToken
from .base import AIRequest, AIResult, ProviderCapabilities


ASYNC_PROVIDER_EVENT_TYPES = frozenset(
    {
        "TEXT_DELTA",
        "SOURCE",
        "TOOL_STATUS",
        "PROGRESS",
        "FINAL",
    }
)


@dataclass(frozen=True)
class AsyncProviderEvent:
    event_type: str
    payload: dict[str, Any] = field(default_factory=dict)
    result: AIResult | None = None

    def __post_init__(self) -> None:
        if self.event_type not in ASYNC_PROVIDER_EVENT_TYPES:
            raise ValueError(f"Unsupported async provider event_type: {self.event_type}")
        if self.event_type == "FINAL" and self.result is None:
            raise ValueError("FINAL async provider event requires AIResult")
        if self.event_type != "FINAL" and self.result is not None:
            raise ValueError("Only FINAL async provider event may carry AIResult")

    @classmethod
    def text_delta(cls, text: str) -> "AsyncProviderEvent":
        return cls(event_type="TEXT_DELTA", payload={"text": str(text)})

    @classmethod
    def source(cls, source: dict[str, Any]) -> "AsyncProviderEvent":
        return cls(event_type="SOURCE", payload=dict(source))

    @classmethod
    def tool_status(cls, status: dict[str, Any]) -> "AsyncProviderEvent":
        return cls(event_type="TOOL_STATUS", payload=dict(status))

    @classmethod
    def progress(cls, progress: dict[str, Any]) -> "AsyncProviderEvent":
        return cls(event_type="PROGRESS", payload=dict(progress))

    @classmethod
    def final(cls, result: AIResult) -> "AsyncProviderEvent":
        return cls(event_type="FINAL", result=result)


class AsyncAIProvider(Protocol):
    def capabilities(self) -> ProviderCapabilities: ...

    def stream(
        self,
        request: AIRequest,
        cancel_token: AsyncCancellationToken,
    ) -> AsyncIterator[AsyncProviderEvent]: ...
