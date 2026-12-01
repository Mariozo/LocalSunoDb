"""Host-neutral asynchronous governed-tool registry for Contract-v2 orchestration."""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Awaitable, Callable
from threading import RLock

from .action_control import ActionController, ActionDisposition, ActionPlan
from .async_operations import AsyncCancellationToken
from .errors import CoreError, ErrorCategory
from .execution_outcome import ExecutionPhase, cancelled_error, normalize_execution_exception
from .tools.contracts import SideEffectLevel, ToolCall, ToolResult, ToolSpec


AsyncToolHandler = Callable[
    [dict[str, object], AsyncCancellationToken],
    Awaitable[ToolResult],
]


class AsyncToolRegistry:
    """Register and execute async tools with optional ActionController governance."""

    def __init__(self, action_controller: ActionController | None = None) -> None:
        self.action_controller = action_controller
        self._specs: dict[str, ToolSpec] = {}
        self._handlers: dict[str, AsyncToolHandler] = {}
        self._confirmation_lock = RLock()
        self._confirmed_ids: set[str] = set()
        self._confirmation_waiters: dict[
            str,
            set[tuple[asyncio.AbstractEventLoop, asyncio.Future[None]]],
        ] = {}

    def register(self, spec: ToolSpec, handler: AsyncToolHandler) -> None:
        spec.validate_schema_policy()
        if spec.id in self._specs:
            raise ValueError(f"Tool already registered: {spec.id}")
        if self.action_controller is not None:
            self.action_controller.register_spec(spec)
        self._specs[spec.id] = spec
        self._handlers[spec.id] = handler

    def spec(self, tool_id: str) -> ToolSpec | None:
        return self._specs.get(str(tool_id or ""))

    def plan_action(
        self,
        call: ToolCall,
        *,
        declared_side_effect: str,
    ) -> ActionPlan | None:
        spec, _ = self._registered(call)
        self._validate_declared_side_effect(spec, declared_side_effect)

        if self.action_controller is None:
            if spec.side_effect in {SideEffectLevel.WRITE, SideEffectLevel.DESTRUCTIVE}:
                raise self._legacy_confirmation_required(spec)
            return None
        return self.action_controller.plan(call)

    def confirm(self, confirmation_id: str) -> None:
        if self.action_controller is None:
            raise CoreError(
                code="async_confirmation_unavailable",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Async action confirmation is not configured",
                retryable=False,
            )

        normalized = str(confirmation_id or "")
        self.action_controller.confirm(normalized)
        with self._confirmation_lock:
            self._confirmed_ids.add(normalized)
            waiters = tuple(self._confirmation_waiters.get(normalized, ()))
        for loop, future in waiters:
            if future.done():
                continue

            def wake(target: asyncio.Future[None] = future) -> None:
                if not target.done():
                    target.set_result(None)

            loop.call_soon_threadsafe(wake)

    async def wait_for_confirmation(
        self,
        plan: ActionPlan,
        cancel_token: AsyncCancellationToken,
    ) -> None:
        if plan.disposition is not ActionDisposition.REQUIRE_CONFIRMATION:
            return
        confirmation_id = str(plan.confirmation_id or "")
        if not confirmation_id:
            raise CoreError(
                code="action_confirmation_required",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Action requires confirmation",
                retryable=False,
                diagnostic=f"action_id={plan.action_id}",
            )

        self._raise_if_cancelled(cancel_token)
        with self._confirmation_lock:
            if confirmation_id in self._confirmed_ids:
                return
            loop = asyncio.get_running_loop()
            confirmation_future: asyncio.Future[None] = loop.create_future()
            waiter = (loop, confirmation_future)
            self._confirmation_waiters.setdefault(confirmation_id, set()).add(waiter)

        cancel_task = asyncio.create_task(cancel_token.wait_cancelled())
        try:
            done, _ = await asyncio.wait(
                {confirmation_future, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_task in done or cancel_token.cancelled:
                raise cancelled_error()
            await confirmation_future
        finally:
            if not cancel_task.done():
                cancel_task.cancel()
            with self._confirmation_lock:
                waiters = self._confirmation_waiters.get(confirmation_id)
                if waiters is not None:
                    waiters.discard(waiter)
                    if not waiters:
                        self._confirmation_waiters.pop(confirmation_id, None)

    async def execute(
        self,
        call: ToolCall,
        *,
        declared_side_effect: str,
        cancel_token: AsyncCancellationToken,
        action_plan: ActionPlan | None = None,
    ) -> ToolResult:
        self._raise_if_cancelled(cancel_token)
        spec, handler = self._registered(call)
        self._validate_declared_side_effect(spec, declared_side_effect)

        receipt_metadata: dict[str, object] = {}
        if self.action_controller is None:
            if spec.side_effect in {SideEffectLevel.WRITE, SideEffectLevel.DESTRUCTIVE}:
                raise self._legacy_confirmation_required(spec)
        else:
            plan = action_plan or self.action_controller.plan(call)
            if plan.disposition is ActionDisposition.REQUIRE_CONFIRMATION and action_plan is None:
                raise self._legacy_confirmation_required(spec)
            receipt = self.action_controller.authorize(plan)
            receipt_metadata = receipt.to_metadata()
            if plan.confirmation_id:
                with self._confirmation_lock:
                    self._confirmed_ids.discard(plan.confirmation_id)

        try:
            result = await handler(copy.deepcopy(call.arguments), cancel_token)
        except Exception as exc:
            raise normalize_execution_exception(exc, ExecutionPhase.TOOL) from exc

        self._raise_if_cancelled(cancel_token)
        if not isinstance(result, ToolResult):
            raise CoreError(
                code="async_tool_invalid_result",
                category=ErrorCategory.TOOL_ERROR,
                user_message="Tool returned an invalid result",
                retryable=False,
                diagnostic=f"tool_id={call.tool_id}; result_type={type(result).__name__}",
            )
        if result.call_id != call.id:
            raise CoreError(
                code="async_tool_result_call_mismatch",
                category=ErrorCategory.TOOL_ERROR,
                user_message="Tool result does not match the requested call",
                retryable=False,
                diagnostic=f"tool_id={call.tool_id}; expected={call.id}; actual={result.call_id}",
            )
        if len(str(result.output)) > spec.max_output_chars:
            raise CoreError(
                code="async_tool_output_exceeds_policy",
                category=ErrorCategory.TOOL_ERROR,
                user_message="Tool output exceeds policy",
                retryable=False,
                diagnostic=f"tool_id={call.tool_id}; max_output_chars={spec.max_output_chars}",
            )

        if not receipt_metadata:
            return result
        metadata = dict(result.metadata)
        metadata.update(receipt_metadata)
        return ToolResult(
            call_id=result.call_id,
            output=result.output,
            sources=result.sources,
            metadata=metadata,
        )

    def _registered(self, call: ToolCall) -> tuple[ToolSpec, AsyncToolHandler]:
        spec = self._specs.get(call.tool_id)
        handler = self._handlers.get(call.tool_id)
        if spec is None or handler is None:
            raise CoreError(
                code="async_tool_not_registered",
                category=ErrorCategory.TOOL_ERROR,
                user_message="Tool is not registered for async execution",
                retryable=False,
                diagnostic=f"tool_id={call.tool_id}",
            )
        return spec, handler

    @staticmethod
    def _validate_declared_side_effect(spec: ToolSpec, declared_side_effect: str) -> None:
        if str(declared_side_effect or "") != spec.side_effect.value:
            raise CoreError(
                code="async_tool_side_effect_mismatch",
                category=ErrorCategory.TOOL_ERROR,
                user_message="Tool side-effect policy does not match the registered executor",
                retryable=False,
                diagnostic=(
                    f"tool_id={spec.id}; declared={declared_side_effect}; "
                    f"registered={spec.side_effect.value}"
                ),
            )

    @staticmethod
    def _legacy_confirmation_required(spec: ToolSpec) -> CoreError:
        return CoreError(
            code="async_tool_confirmation_required",
            category=ErrorCategory.TOOL_ERROR,
            user_message="Tool requires confirmation before async execution",
            retryable=False,
            diagnostic=f"tool_id={spec.id}; side_effect={spec.side_effect.value}",
        )

    @staticmethod
    def _raise_if_cancelled(cancel_token: AsyncCancellationToken) -> None:
        if cancel_token.cancelled:
            raise cancelled_error()
