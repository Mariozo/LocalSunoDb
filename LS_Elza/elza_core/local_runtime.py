"""Host-neutral deterministic LOCAL execution runtime."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from .context import ElzaContext
from .errors import CoreError, ErrorCategory
from .model import SourceRef
from .routing import RouteResult


@dataclass(frozen=True)
class LocalRouteResult(RouteResult):
    """Extended LOCAL routing result without modifying the extracted Router baseline."""

    target: str = ""


@dataclass(frozen=True)
class LocalExecutionRequest:
    message: str
    context: ElzaContext
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LocalExecutionResult:
    text: str
    sources: tuple[SourceRef, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


LocalHandler = Callable[[LocalExecutionRequest], LocalExecutionResult]


class LocalRuntime:
    """Registry and executor for deterministic Core-local handlers."""

    def __init__(self):
        self._handlers: dict[str, LocalHandler] = {}

    def register(self, handler_id: str, handler: LocalHandler) -> None:
        clean_id = str(handler_id or "").strip()
        if not clean_id:
            raise ValueError("Local handler id must be a non-empty string")
        if clean_id in self._handlers:
            raise ValueError(f"Local handler already registered: {clean_id}")
        self._handlers[clean_id] = handler

    def execute(self, handler_id: str, request: LocalExecutionRequest) -> LocalExecutionResult:
        clean_id = str(handler_id or "").strip()
        if not clean_id:
            raise CoreError(
                code="local_route_missing_target",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="LOCAL route did not identify a deterministic handler",
                retryable=False,
            )

        handler = self._handlers.get(clean_id)
        if handler is None:
            raise CoreError(
                code="local_handler_not_found",
                category=ErrorCategory.UNSUPPORTED,
                user_message="Requested LOCAL handler is not available",
                retryable=False,
            )

        try:
            result = handler(request)
        except CoreError:
            raise
        except Exception as exc:
            raise CoreError(
                code="local_execution_error",
                category=ErrorCategory.INTERNAL,
                user_message="Deterministic LOCAL execution failed",
                retryable=False,
                diagnostic=str(exc),
            ) from exc

        if not isinstance(result, LocalExecutionResult):
            raise CoreError(
                code="local_invalid_result",
                category=ErrorCategory.INTERNAL,
                user_message="Deterministic LOCAL handler returned an invalid result",
                retryable=False,
            )
        return result
