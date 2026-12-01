"""Host-neutral execution outcome normalization and provenance consolidation."""

from __future__ import annotations

from enum import Enum
from typing import Iterable

from .contract import ProvenanceItem
from .contract_v2 import ProvenanceItemV2
from .errors import CoreError, ErrorCategory


class ExecutionPhase(str, Enum):
    PROVIDER = "PROVIDER"
    TOOL = "TOOL"


def _diagnostic(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


def normalize_execution_exception(exc: Exception, phase: ExecutionPhase) -> CoreError:
    """Convert provider/tool failures to structured Core errors.

    Existing CoreError objects pass through unchanged so prior structured
    semantics are not rewritten. Raw exception details are diagnostic-only.
    """

    if isinstance(exc, CoreError):
        return exc

    if phase is ExecutionPhase.PROVIDER:
        if isinstance(exc, TimeoutError):
            return CoreError(
                code="provider_timeout",
                category=ErrorCategory.TIMEOUT,
                user_message="Provider request timed out",
                retryable=True,
                diagnostic=_diagnostic(exc),
            )
        if isinstance(exc, ConnectionError):
            return CoreError(
                code="provider_network_error",
                category=ErrorCategory.NETWORK,
                user_message="Provider network request failed",
                retryable=True,
                diagnostic=_diagnostic(exc),
            )
        return CoreError(
            code="provider_execution_error",
            category=ErrorCategory.PROVIDER_ERROR,
            user_message="Provider request failed",
            retryable=False,
            diagnostic=_diagnostic(exc),
        )

    if phase is ExecutionPhase.TOOL:
        if isinstance(exc, TimeoutError):
            return CoreError(
                code="tool_timeout",
                category=ErrorCategory.TIMEOUT,
                user_message="Tool execution timed out",
                retryable=True,
                diagnostic=_diagnostic(exc),
            )
        if isinstance(exc, PermissionError):
            return CoreError(
                code="tool_permission_denied",
                category=ErrorCategory.TOOL_ERROR,
                user_message="Tool execution denied",
                retryable=False,
                diagnostic=_diagnostic(exc),
            )
        return CoreError(
            code="tool_execution_error",
            category=ErrorCategory.TOOL_ERROR,
            user_message="Tool execution failed",
            retryable=False,
            diagnostic=_diagnostic(exc),
        )

    raise ValueError(f"Unsupported execution phase: {phase}")


def cancelled_error() -> CoreError:
    return CoreError(
        code="operation_cancelled",
        category=ErrorCategory.CANCELLED,
        user_message="Operation was cancelled",
        retryable=False,
    )


def dedupe_v1_provenance(items: Iterable[ProvenanceItem]) -> tuple[ProvenanceItem, ...]:
    seen: set[tuple[str, str]] = set()
    result: list[ProvenanceItem] = []
    for item in items:
        key = (item.id, item.kind)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return tuple(result)


def dedupe_v2_provenance(items: Iterable[ProvenanceItemV2]) -> tuple[ProvenanceItemV2, ...]:
    seen: set[tuple[str, str]] = set()
    result: list[ProvenanceItemV2] = []
    for item in items:
        key = (item.id, item.kind)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return tuple(result)
