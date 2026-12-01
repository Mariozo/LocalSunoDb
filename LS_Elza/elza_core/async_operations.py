"""Request-scoped async operation identity and cancellation for Contract v2."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from threading import RLock


class DuplicateRequestError(ValueError):
    """Raised when the same request_id is started while already active."""


class AsyncCancellationToken:
    """Cancellation token that is observable from async provider code.

    `cancel()` is synchronous so hosts may request cancellation without awaiting.
    `wait_cancelled()` is awaitable and wakes safely even when `cancel()` is
    invoked from another thread.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._cancelled = False
        self._waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Future[None]]] = set()

    @property
    def cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    def cancel(self) -> None:
        with self._lock:
            if self._cancelled:
                return
            self._cancelled = True
            waiters = tuple(self._waiters)

        for loop, future in waiters:
            if future.done():
                continue

            def wake(target: asyncio.Future[None] = future) -> None:
                if not target.done():
                    target.set_result(None)

            loop.call_soon_threadsafe(wake)

    async def wait_cancelled(self) -> None:
        with self._lock:
            if self._cancelled:
                return
            loop = asyncio.get_running_loop()
            future: asyncio.Future[None] = loop.create_future()
            waiter = (loop, future)
            self._waiters.add(waiter)

        try:
            await future
        finally:
            with self._lock:
                self._waiters.discard(waiter)


@dataclass
class AsyncOperation:
    request_id: str
    conversation_id: str
    token: AsyncCancellationToken = field(default_factory=AsyncCancellationToken)


class AsyncOperationRegistry:
    """Track independent active operations by request_id.

    Unlike the legacy Contract-v1 OperationRegistry, starting another request in
    the same conversation does not cancel the previous request.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._active: dict[str, AsyncOperation] = {}

    def start(self, request_id: str, conversation_id: str) -> AsyncOperation:
        if not request_id:
            raise ValueError("request_id must be non-empty")
        if not conversation_id:
            raise ValueError("conversation_id must be non-empty")
        with self._lock:
            if request_id in self._active:
                raise DuplicateRequestError(f"request_id already active: {request_id}")
            operation = AsyncOperation(
                request_id=request_id,
                conversation_id=conversation_id,
            )
            self._active[request_id] = operation
            return operation

    def cancel(self, request_id: str) -> bool:
        with self._lock:
            operation = self._active.get(request_id)
        if operation is None:
            return False
        operation.token.cancel()
        return True

    def is_active(self, operation: AsyncOperation) -> bool:
        with self._lock:
            return self._active.get(operation.request_id) is operation

    def finish(self, operation: AsyncOperation) -> None:
        with self._lock:
            if self._active.get(operation.request_id) is operation:
                self._active.pop(operation.request_id, None)
