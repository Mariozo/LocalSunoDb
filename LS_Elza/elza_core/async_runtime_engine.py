"""Host-neutral asynchronous execution facade for Elza Core Contract v2."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from .async_operations import AsyncOperationRegistry, DuplicateRequestError
from .async_tools import AsyncToolRegistry
from .context_v2 import V2ConversationContext
from .contract_v2 import (
    CONTRACT_VERSION_V2,
    CoreEvent,
    CoreRequestV2,
    CoreResponseV2,
    ErrorInfoV2,
    ProvenanceItemV2,
    ToolResultV2,
    ToolTraceEntry,
)
from .errors import CoreError, ErrorCategory
from .execution_outcome import (
    ExecutionPhase,
    dedupe_v2_provenance,
    normalize_execution_exception,
)
from .fresh_information import FreshInformationRouter
from .fresh_runtime import FreshWebPreflight
from .model import SourceRef, new_id
from .orchestration_v2 import V2DecisionEngine, V2ExecutionMode, V2OrchestrationDecision
from .policy import PolicyDecision
from .policy_v2 import V2SkillPolicyReleaseGate
from .providers.async_base import AsyncAIProvider, AsyncProviderEvent
from .providers.base import AIRequest, AIResult
from .tools.contracts import ToolCall as RuntimeToolCall


MAX_PROVIDER_TOOL_ROUNDS = 4
MAX_PROVIDER_TOOL_CALLS = 8


class ElzaCoreAsyncV2:
    """Execute one Contract-v2 request as an asynchronous CoreEvent stream."""

    def __init__(
        self,
        *,
        provider: AsyncAIProvider,
        operations: AsyncOperationRegistry | None = None,
        tool_registry: AsyncToolRegistry | None = None,
        fresh_information_router: FreshInformationRouter | None = None,
        fresh_web_preflight: FreshWebPreflight | None = None,
        decision_engine: V2DecisionEngine | None = None,
        conversation_context: V2ConversationContext | None = None,
        skill_policy_release_gate: V2SkillPolicyReleaseGate | None = None,
    ) -> None:
        self.provider = provider
        self.operations = operations or AsyncOperationRegistry()
        self.tool_registry = tool_registry
        self.fresh_information_router = fresh_information_router
        self.fresh_web_preflight = fresh_web_preflight or FreshWebPreflight()
        self.decision_engine = decision_engine
        self.conversation_context = conversation_context
        self.skill_policy_release_gate = skill_policy_release_gate or V2SkillPolicyReleaseGate()

    def cancel(self, request_id: str) -> bool:
        """Cancel one active request without affecting sibling requests."""
        return self.operations.cancel(request_id)

    def confirm(self, confirmation_id: str) -> None:
        """Confirm one exact ActionController-issued async tool action."""
        if self.tool_registry is None:
            raise CoreError(
                code="async_confirmation_unavailable",
                category=ErrorCategory.INVALID_REQUEST,
                user_message="Async action confirmation is not configured",
                retryable=False,
            )
        self.tool_registry.confirm(confirmation_id)

    async def stream(self, request: CoreRequestV2) -> AsyncIterator[CoreEvent]:
        if request.contract_version != CONTRACT_VERSION_V2:
            raise ValueError("Unsupported Elza Core async contract version")

        try:
            operation = self.operations.start(request.request_id, request.conversation_id)
        except DuplicateRequestError as exc:
            yield self._error_event(
                request,
                sequence=1,
                code="duplicate_request_id",
                message=str(exc),
                category="invalid_request",
                retryable=False,
            )
            return

        sequence = 1
        provenance: list[ProvenanceItemV2] = []
        source_keys: set[tuple[str, str]] = set()
        tool_results: list[ToolResultV2] = []
        tool_trace: list[ToolTraceEntry] = []
        messages: list[dict[str, Any]] = [{"role": "user", "content": request.message}]
        context_metadata: dict[str, object] | None = None
        decision: V2OrchestrationDecision | None = None
        provider_state = dict(request.provider_state)
        provider_rounds = 0
        total_tool_calls = 0
        fresh_web_calls = 0
        prior_outputs: dict[str, str] = {}

        try:
            yield CoreEvent(
                contract_version=CONTRACT_VERSION_V2,
                request_id=request.request_id,
                conversation_id=request.conversation_id,
                sequence=sequence,
                event_type="START",
                payload={
                    "request_id": request.request_id,
                    "conversation_id": request.conversation_id,
                    "message_id": request.message_id,
                },
            )
            sequence += 1

            if operation.token.cancelled:
                yield self._cancelled_event(request, sequence)
                return

            if self.conversation_context is not None:
                context_result = self.conversation_context.build(request)
                messages = list(context_result.messages)
                context_metadata = dict(context_result.metadata)

            if self.decision_engine is not None:
                decision = self.decision_engine.decide(request)
                if decision.mode is V2ExecutionMode.CLARIFY:
                    response = self._final_response(
                        request,
                        AIResult(text=""),
                        [],
                        provider_rounds=0,
                        execution_metadata=self._orchestration_metadata(
                            decision,
                            context_metadata=context_metadata,
                            clarification_required=True,
                        ),
                    )
                    yield CoreEvent(
                        contract_version=CONTRACT_VERSION_V2,
                        request_id=request.request_id,
                        conversation_id=request.conversation_id,
                        sequence=sequence,
                        event_type="FINAL",
                        payload=response.to_dict(),
                    )
                    return
                if decision.mode is V2ExecutionMode.BLOCK:
                    yield self._error_event(
                        request,
                        sequence=sequence,
                        code="request_blocked",
                        message="Request was blocked by Core policy",
                        category="invalid_request",
                        retryable=False,
                    )
                    return

            if operation.token.cancelled:
                yield self._cancelled_event(request, sequence)
                return

            fresh_plan = None
            if decision is not None:
                if decision.mode is V2ExecutionMode.FRESH_WEB:
                    if decision.fresh_decision is None:
                        raise CoreError(
                            code="fresh_web_route_missing_decision",
                            category=ErrorCategory.INTERNAL,
                            user_message="Fresh web route is not configured",
                            retryable=False,
                        )
                    fresh_plan = self.fresh_web_preflight.prepare_decision(
                        request,
                        decision.fresh_decision,
                    )
            elif self.fresh_information_router is not None:
                # Exact 1.12 compatibility path when unified orchestration is not configured.
                fresh_plan = self.fresh_web_preflight.prepare(
                    request,
                    self.fresh_information_router,
                )

            if fresh_plan is not None:
                yield self._tool_status_event(
                    request,
                    sequence,
                    call_id=fresh_plan.call.id,
                    tool_id=fresh_plan.call.tool_id,
                    status="started",
                    metadata={"fresh_information_rule": fresh_plan.rule_id},
                )
                sequence += 1

                fresh_result = await self.fresh_web_preflight.execute(
                    fresh_plan,
                    registry=self.tool_registry,
                    cancel_token=operation.token,
                )
                if operation.token.cancelled:
                    yield self._cancelled_event(request, sequence)
                    return

                tool_results.append(fresh_result.tool_result)
                tool_trace.append(fresh_result.tool_trace)
                for source in fresh_result.provenance:
                    key = (source.id, source.kind)
                    if key in source_keys:
                        continue
                    source_keys.add(key)
                    provenance.append(source)
                    yield CoreEvent(
                        contract_version=CONTRACT_VERSION_V2,
                        request_id=request.request_id,
                        conversation_id=request.conversation_id,
                        sequence=sequence,
                        event_type="SOURCE",
                        payload=source.to_dict(),
                    )
                    sequence += 1

                yield self._tool_status_event(
                    request,
                    sequence,
                    call_id=fresh_result.call.id,
                    tool_id=fresh_result.call.tool_id,
                    status="completed",
                    metadata=dict(fresh_result.tool_trace.metadata),
                )
                sequence += 1
                messages.append(fresh_result.assistant_message)
                messages.append(fresh_result.tool_message)
                fresh_web_calls = 1

            while True:
                if operation.token.cancelled:
                    yield self._cancelled_event(request, sequence)
                    return

                provider_rounds += 1
                provider_request = self._provider_request(
                    request,
                    messages=tuple(messages),
                    provider_state=provider_state,
                )
                round_result: AIResult | None = None

                async for provider_event in self.provider.stream(provider_request, operation.token):
                    if operation.token.cancelled:
                        yield self._cancelled_event(request, sequence)
                        return

                    if not isinstance(provider_event, AsyncProviderEvent):
                        raise TypeError("Async provider yielded an invalid event")

                    if provider_event.event_type == "FINAL":
                        round_result = provider_event.result
                        if round_result is None:
                            raise ValueError("Async provider FINAL event has no result")
                        break

                    if provider_event.event_type == "SOURCE":
                        source = ProvenanceItemV2.from_dict(provider_event.payload)
                        key = (source.id, source.kind)
                        if key in source_keys:
                            continue
                        source_keys.add(key)
                        provenance.append(source)

                    yield CoreEvent(
                        contract_version=CONTRACT_VERSION_V2,
                        request_id=request.request_id,
                        conversation_id=request.conversation_id,
                        sequence=sequence,
                        event_type=provider_event.event_type,
                        payload=dict(provider_event.payload),
                    )
                    sequence += 1

                if operation.token.cancelled:
                    yield self._cancelled_event(request, sequence)
                    return

                if round_result is None:
                    yield self._error_event(
                        request,
                        sequence=sequence,
                        code="provider_stream_incomplete",
                        message="Provider stream ended without a final result",
                        category="provider_error",
                        retryable=True,
                    )
                    return

                raw_calls = tuple(round_result.tool_calls or ())
                if not raw_calls:
                    final_provenance = list(dedupe_v2_provenance(provenance))
                    policy_decision: PolicyDecision | None = None
                    if decision is not None:
                        policy_decision = self.skill_policy_release_gate.authorize(
                            decision.skill_selection,
                            final_provenance,
                        )
                    response = self._final_response(
                        request,
                        round_result,
                        final_provenance,
                        tool_results=tool_results,
                        tool_trace=tool_trace,
                        provider_rounds=provider_rounds,
                        total_tool_calls=total_tool_calls,
                        fresh_web_calls=fresh_web_calls,
                        execution_metadata=self._orchestration_metadata(
                            decision,
                            context_metadata=context_metadata,
                            policy_decision=policy_decision,
                        ),
                    )
                    yield CoreEvent(
                        contract_version=CONTRACT_VERSION_V2,
                        request_id=request.request_id,
                        conversation_id=request.conversation_id,
                        sequence=sequence,
                        event_type="FINAL",
                        payload=response.to_dict(),
                    )
                    return

                if self.tool_registry is None:
                    yield self._error_event(
                        request,
                        sequence=sequence,
                        code="async_tool_calls_unsupported",
                        message="Async provider returned tool calls before async tool orchestration is enabled",
                        category="tool_error",
                        retryable=False,
                    )
                    return

                tool_round = provider_rounds
                if tool_round > MAX_PROVIDER_TOOL_ROUNDS:
                    raise CoreError(
                        code="provider_tool_round_limit",
                        category=ErrorCategory.TOOL_ERROR,
                        user_message="Provider exceeded the safe tool-call round limit",
                        retryable=False,
                    )
                if total_tool_calls + len(raw_calls) > MAX_PROVIDER_TOOL_CALLS:
                    raise CoreError(
                        code="provider_tool_call_limit",
                        category=ErrorCategory.TOOL_ERROR,
                        user_message="Provider exceeded the safe tool-call limit",
                        retryable=False,
                    )

                calls = [self._runtime_call(raw_call) for raw_call in raw_calls]
                call_ids = [call.id for call in calls]
                if len(set(call_ids)) != len(call_ids):
                    raise CoreError(
                        code="duplicate_tool_call_id",
                        category=ErrorCategory.TOOL_ERROR,
                        user_message="Provider returned duplicate tool call identifiers",
                        retryable=False,
                    )
                declarations = self._declarations(request)
                for call in calls:
                    if call.tool_id not in declarations:
                        raise CoreError(
                            code="undeclared_tool",
                            category=ErrorCategory.TOOL_ERROR,
                            user_message="Provider requested an undeclared tool",
                            retryable=False,
                        )

                messages.append(
                    {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": call.id,
                                "tool_id": call.tool_id,
                                "arguments": dict(call.arguments),
                            }
                            for call in calls
                        ],
                    }
                )

                total_tool_calls += len(calls)
                for call in calls:
                    if operation.token.cancelled:
                        yield self._cancelled_event(request, sequence)
                        return

                    declaration = declarations[call.tool_id]
                    action_plan = self.tool_registry.plan_action(
                        call,
                        declared_side_effect=declaration.side_effect,
                    )
                    if action_plan is not None and action_plan.confirmation_id:
                        yield self._tool_status_event(
                            request,
                            sequence,
                            call_id=call.id,
                            tool_id=call.tool_id,
                            status="confirmation_required",
                            metadata={
                                "action_id": action_plan.action_id,
                                "confirmation_id": action_plan.confirmation_id,
                                "side_effect": action_plan.side_effect.value,
                                "fingerprint": action_plan.fingerprint,
                            },
                        )
                        sequence += 1
                        await self.tool_registry.wait_for_confirmation(
                            action_plan,
                            operation.token,
                        )
                        if operation.token.cancelled:
                            yield self._cancelled_event(request, sequence)
                            return

                    yield self._tool_status_event(
                        request,
                        sequence,
                        call_id=call.id,
                        tool_id=call.tool_id,
                        status="started",
                    )
                    sequence += 1

                    runtime_result = await self.tool_registry.execute(
                        call,
                        declared_side_effect=declaration.side_effect,
                        cancel_token=operation.token,
                        action_plan=action_plan,
                    )
                    if operation.token.cancelled:
                        yield self._cancelled_event(request, sequence)
                        return

                    fingerprint = self._tool_fingerprint(call)
                    canonical_output = self._canonical_output(runtime_result.output)
                    previous_output = prior_outputs.get(fingerprint)
                    if previous_output is not None and previous_output == canonical_output:
                        raise CoreError(
                            code="repeated_tool_call_no_progress",
                            category=ErrorCategory.TOOL_ERROR,
                            user_message="Repeated tool call produced no new information",
                            retryable=False,
                        )
                    prior_outputs[fingerprint] = canonical_output

                    converted_sources = tuple(
                        self._provenance(source) for source in runtime_result.sources
                    )
                    contract_result = ToolResultV2(
                        call_id=runtime_result.call_id,
                        output=runtime_result.output,
                        provenance=converted_sources,
                        metadata=dict(runtime_result.metadata),
                    )
                    tool_results.append(contract_result)
                    tool_trace.append(
                        ToolTraceEntry(
                            call_id=call.id,
                            tool_id=call.tool_id,
                            status="completed",
                            metadata=dict(runtime_result.metadata),
                        )
                    )

                    for source in converted_sources:
                        key = (source.id, source.kind)
                        if key in source_keys:
                            continue
                        source_keys.add(key)
                        provenance.append(source)
                        yield CoreEvent(
                            contract_version=CONTRACT_VERSION_V2,
                            request_id=request.request_id,
                            conversation_id=request.conversation_id,
                            sequence=sequence,
                            event_type="SOURCE",
                            payload=source.to_dict(),
                        )
                        sequence += 1

                    yield self._tool_status_event(
                        request,
                        sequence,
                        call_id=call.id,
                        tool_id=call.tool_id,
                        status="completed",
                        metadata=dict(runtime_result.metadata),
                    )
                    sequence += 1
                    messages.append(
                        {
                            "role": "tool",
                            "call_id": runtime_result.call_id,
                            "tool_id": call.tool_id,
                            "output": runtime_result.output,
                        }
                    )

                provider_state = dict(round_result.provider_metadata or {})

        except Exception as exc:
            if operation.token.cancelled:
                yield self._cancelled_event(request, sequence)
                return
            normalized = normalize_execution_exception(exc, ExecutionPhase.PROVIDER)
            yield self._error_event(
                request,
                sequence=sequence,
                code=normalized.code,
                message=normalized.user_message,
                category=normalized.category.value.lower(),
                retryable=normalized.retryable,
            )
        finally:
            self.operations.finish(operation)

    @staticmethod
    def _provider_request(
        request: CoreRequestV2,
        *,
        messages: tuple[dict[str, Any], ...] | None = None,
        provider_state: dict[str, Any] | None = None,
    ) -> AIRequest:
        metadata: list[tuple[str, Any]] = [
            ("request_id", request.request_id),
            ("conversation_id", request.conversation_id),
            ("contract_version", request.contract_version),
            ("language", request.language),
            ("context_snapshot", tuple(item.to_dict() for item in request.context_snapshot)),
            ("request_metadata", dict(request.metadata)),
        ]
        effective_state = request.provider_state if provider_state is None else provider_state
        if effective_state:
            metadata.append(("provider_state", dict(effective_state)))

        return AIRequest(
            instructions="",
            messages=(
                tuple(messages)
                if messages is not None
                else ({"role": "user", "content": request.message},)
            ),
            attachments=tuple(item.to_dict() for item in request.attachments),
            tools=tuple(tool.to_dict() for tool in request.tools),
            metadata=tuple(metadata),
        )

    @staticmethod
    def _final_response(
        request: CoreRequestV2,
        result: AIResult,
        provenance: list[ProvenanceItemV2],
        *,
        tool_results: list[ToolResultV2] | None = None,
        tool_trace: list[ToolTraceEntry] | None = None,
        provider_rounds: int = 1,
        total_tool_calls: int = 0,
        fresh_web_calls: int = 0,
        execution_metadata: dict[str, Any] | None = None,
    ) -> CoreResponseV2:
        metadata: dict[str, Any] = {
            "provider_rounds": provider_rounds,
            "tool_calls": total_tool_calls,
        }
        if fresh_web_calls:
            metadata["fresh_web_calls"] = fresh_web_calls
        if result.provider_request_id:
            metadata["provider_request_id"] = result.provider_request_id
        if result.usage:
            metadata["usage"] = dict(result.usage)
        if execution_metadata:
            metadata.update(execution_metadata)

        return CoreResponseV2(
            contract_version=CONTRACT_VERSION_V2,
            conversation_id=request.conversation_id,
            request_id=request.request_id,
            assistant_message_id=new_id(),
            reply_to_message_id=request.message_id,
            text=result.text,
            speech_text="",
            tool_results=tuple(tool_results or ()),
            tool_trace=tuple(tool_trace or ()),
            provenance=tuple(provenance),
            provider_state=dict(result.provider_metadata or {}),
            error=None,
            metadata=metadata,
        )

    @staticmethod
    def _orchestration_metadata(
        decision: V2OrchestrationDecision | None,
        *,
        context_metadata: dict[str, object] | None = None,
        policy_decision: PolicyDecision | None = None,
        clarification_required: bool = False,
    ) -> dict[str, Any]:
        metadata: dict[str, Any] = {}
        if decision is not None:
            metadata["route"] = decision.mode.value
            if decision.reason:
                metadata["route_reason"] = decision.reason
            if decision.rule_id:
                metadata["route_rule_id"] = decision.rule_id
            if decision.skill_selection is not None:
                metadata["skill_id"] = decision.skill_selection.skill.id
                metadata["skill_score"] = decision.skill_selection.score
                if decision.skill_selection.reason:
                    metadata["skill_reason"] = decision.skill_selection.reason
        if policy_decision is not None and policy_decision.policy_id:
            metadata["policy_id"] = policy_decision.policy_id
        if context_metadata is not None:
            metadata["context_budget"] = dict(context_metadata)
        if clarification_required:
            metadata["clarification_required"] = True
        return metadata

    @staticmethod
    def _declarations(request: CoreRequestV2) -> dict[str, Any]:
        declarations: dict[str, Any] = {}
        for tool in request.tools:
            if tool.id in declarations:
                raise CoreError(
                    code="duplicate_tool_declaration",
                    category=ErrorCategory.TOOL_ERROR,
                    user_message="Request contains duplicate tool declarations",
                    retryable=False,
                )
            declarations[tool.id] = tool
        return declarations

    @staticmethod
    def _runtime_call(raw_call: Any) -> RuntimeToolCall:
        if isinstance(raw_call, RuntimeToolCall):
            return raw_call
        if isinstance(raw_call, dict):
            try:
                call_id = str(raw_call["id"])
                tool_id = str(raw_call["tool_id"])
                arguments = dict(raw_call.get("arguments", {}))
            except (KeyError, TypeError, ValueError) as exc:
                raise CoreError(
                    code="invalid_tool_call",
                    category=ErrorCategory.TOOL_ERROR,
                    user_message="Provider returned an invalid tool call",
                    retryable=False,
                    diagnostic=f"{type(exc).__name__}: {exc}",
                ) from exc
            if not call_id or not tool_id:
                raise CoreError(
                    code="invalid_tool_call",
                    category=ErrorCategory.TOOL_ERROR,
                    user_message="Provider returned an invalid tool call",
                    retryable=False,
                )
            return RuntimeToolCall(id=call_id, tool_id=tool_id, arguments=arguments)
        raise CoreError(
            code="invalid_tool_call",
            category=ErrorCategory.TOOL_ERROR,
            user_message="Provider returned an invalid tool call",
            retryable=False,
        )

    @staticmethod
    def _tool_fingerprint(call: RuntimeToolCall) -> str:
        try:
            arguments = json.dumps(
                call.arguments,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            )
        except (TypeError, ValueError) as exc:
            raise CoreError(
                code="invalid_tool_call",
                category=ErrorCategory.TOOL_ERROR,
                user_message="Provider returned an invalid tool call",
                retryable=False,
                diagnostic=f"Tool arguments are not canonical JSON: {exc}",
            ) from exc
        return f"{call.tool_id}:{arguments}"

    @staticmethod
    def _canonical_output(output: Any) -> str:
        try:
            return json.dumps(
                output,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                default=repr,
            )
        except (TypeError, ValueError):
            return repr(output)

    @staticmethod
    def _provenance(source: SourceRef) -> ProvenanceItemV2:
        return ProvenanceItemV2(
            id=source.id,
            kind=source.kind,
            label=source.label,
            detail=source.detail,
            metadata=dict(source.metadata),
        )

    @staticmethod
    def _tool_status_event(
        request: CoreRequestV2,
        sequence: int,
        *,
        call_id: str,
        tool_id: str,
        status: str,
        metadata: dict[str, Any] | None = None,
    ) -> CoreEvent:
        payload: dict[str, Any] = {
            "call_id": call_id,
            "tool_id": tool_id,
            "status": status,
        }
        if metadata:
            payload["metadata"] = dict(metadata)
        return CoreEvent(
            contract_version=CONTRACT_VERSION_V2,
            request_id=request.request_id,
            conversation_id=request.conversation_id,
            sequence=sequence,
            event_type="TOOL_STATUS",
            payload=payload,
        )

    @staticmethod
    def _cancelled_event(request: CoreRequestV2, sequence: int) -> CoreEvent:
        return CoreEvent(
            contract_version=CONTRACT_VERSION_V2,
            request_id=request.request_id,
            conversation_id=request.conversation_id,
            sequence=sequence,
            event_type="CANCELLED",
            payload={
                "request_id": request.request_id,
                "conversation_id": request.conversation_id,
            },
        )

    @staticmethod
    def _error_event(
        request: CoreRequestV2,
        *,
        sequence: int,
        code: str,
        message: str,
        category: str,
        retryable: bool,
    ) -> CoreEvent:
        error = ErrorInfoV2(
            code=code,
            message=message,
            category=category,
            retryable=retryable,
        )
        return CoreEvent(
            contract_version=CONTRACT_VERSION_V2,
            request_id=request.request_id,
            conversation_id=request.conversation_id,
            sequence=sequence,
            event_type="ERROR",
            payload={
                "request_id": request.request_id,
                "conversation_id": request.conversation_id,
                "error": error.to_dict(),
            },
        )
