"""Public Contract-v2 async facade with attachment, memory, preferences and speech gates."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from .async_operations import AsyncCancellationToken, AsyncOperationRegistry
from .async_runtime_engine import (
    MAX_PROVIDER_TOOL_CALLS,
    MAX_PROVIDER_TOOL_ROUNDS,
    ElzaCoreAsyncV2 as _EngineElzaCoreAsyncV2,
)
from .async_tools import AsyncToolRegistry
from .attachment_v2 import AttachmentPolicyV2, AttachmentResolverV2, V2AttachmentRuntime
from .context_v2 import V2ConversationContext
from .contract_v2 import AttachmentV2, CoreEvent, CoreRequestV2
from .errors import CoreError, ErrorCategory
from .fresh_information import FreshInformationRouter
from .fresh_runtime import FreshWebPreflight
from .memory_context_v2 import V2MemoryContext, V2MemoryContextResult
from .memory_write_runtime_v2 import V2MemoryWriteRuntime
from .orchestration_v2 import V2DecisionEngine
from .policy_v2 import V2SkillPolicyReleaseGate
from .providers.async_base import AsyncAIProvider, AsyncProviderEvent
from .providers.base import AIRequest
from .speech_v2 import speech_safe_text
from .user_preferences_v2 import UserPreferencesV2, resolve_user_preferences


class _UserPreferencesProvider:
    """Apply validated request-scoped provider instructions without touching engine semantics."""

    def __init__(self, provider: AsyncAIProvider) -> None:
        self._provider = provider
        self._instructions: dict[str, str] = {}

    def capabilities(self):
        return self._provider.capabilities()

    def prepare(self, request_id: str, instructions: str) -> None:
        self._instructions[str(request_id or "")] = str(instructions or "")

    async def stream(
        self,
        request: AIRequest,
        cancel_token: AsyncCancellationToken,
    ) -> AsyncIterator[AsyncProviderEvent]:
        metadata = dict(request.metadata)
        request_id = str(metadata.get("request_id", ""))
        preference_instructions = self._instructions.get(request_id, "")
        if request.instructions and preference_instructions:
            instructions = f"{request.instructions}\n\n{preference_instructions}"
        else:
            instructions = request.instructions or preference_instructions
        adapted = AIRequest(
            instructions=instructions,
            messages=request.messages,
            attachments=request.attachments,
            tools=request.tools,
            limits=request.limits,
            metadata=request.metadata,
        )
        async for event in self._provider.stream(adapted, cancel_token):
            yield event

    def clear(self, request_id: str) -> None:
        self._instructions.pop(str(request_id or ""), None)


class _AttachmentResolvingProvider:
    """Adapt opaque Contract-v2 attachment descriptors to validated provider bytes."""

    def __init__(
        self,
        provider: AsyncAIProvider,
        attachment_runtime: V2AttachmentRuntime,
    ) -> None:
        self._provider = provider
        self._attachment_runtime = attachment_runtime
        self._prepared: dict[str, tuple[dict[str, Any], ...]] = {}

    def capabilities(self):
        return self._provider.capabilities()

    async def stream(
        self,
        request: AIRequest,
        cancel_token: AsyncCancellationToken,
    ) -> AsyncIterator[AsyncProviderEvent]:
        metadata = dict(request.metadata)
        request_id = str(metadata.get("request_id", ""))
        prepared: tuple[dict[str, Any], ...] = ()
        if request.attachments:
            if request_id not in self._prepared:
                declarations = tuple(
                    AttachmentV2.from_dict(item)
                    for item in request.attachments
                )
                self._prepared[request_id] = await self._attachment_runtime.prepare_declarations(
                    declarations,
                    provider_capabilities=self._provider.capabilities(),
                    cancel_token=cancel_token,
                )
            prepared = self._prepared[request_id]

        adapted = AIRequest(
            instructions=request.instructions,
            messages=request.messages,
            attachments=prepared,
            tools=request.tools,
            limits=request.limits,
            metadata=request.metadata,
        )
        async for event in self._provider.stream(adapted, cancel_token):
            yield event

    def consumed_count(self, request_id: str) -> int:
        return len(self._prepared.get(str(request_id or ""), ()))

    def clear(self, request_id: str) -> None:
        self._prepared.pop(str(request_id or ""), None)


class _MemoryContextProvider:
    """Inject one cached Memory v1 context message only when provider execution occurs."""

    def __init__(
        self,
        provider: AsyncAIProvider,
        memory_context: V2MemoryContext | None,
    ) -> None:
        self._provider = provider
        self._memory_context = memory_context
        self._requests: dict[str, CoreRequestV2] = {}
        self._results: dict[str, V2MemoryContextResult] = {}

    def capabilities(self):
        return self._provider.capabilities()

    def prepare(self, request: CoreRequestV2) -> None:
        self._requests[request.request_id] = request

    async def stream(
        self,
        request: AIRequest,
        cancel_token: AsyncCancellationToken,
    ) -> AsyncIterator[AsyncProviderEvent]:
        if self._memory_context is None:
            async for event in self._provider.stream(request, cancel_token):
                yield event
            return

        metadata = dict(request.metadata)
        request_id = str(metadata.get("request_id", ""))
        core_request = self._requests.get(request_id)
        if core_request is None:
            raise CoreError(
                code="memory_context_request_missing",
                category=ErrorCategory.INTERNAL,
                user_message="Long-term memory context could not be prepared",
                retryable=False,
                diagnostic=f"request_id={request_id!r}",
            )

        result = self._results.get(request_id)
        if result is None:
            result = await self._memory_context.build(core_request)
            self._results[request_id] = result

        messages = request.messages
        if result.message is not None:
            messages = (dict(result.message), *messages)

        adapted = AIRequest(
            instructions=request.instructions,
            messages=tuple(messages),
            attachments=request.attachments,
            tools=request.tools,
            limits=request.limits,
            metadata=request.metadata,
        )
        async for event in self._provider.stream(adapted, cancel_token):
            yield event

    def metadata(self, request_id: str) -> dict[str, object] | None:
        result = self._results.get(str(request_id or ""))
        return None if result is None else dict(result.metadata)

    def clear(self, request_id: str) -> None:
        key = str(request_id or "")
        self._requests.pop(key, None)
        self._results.pop(key, None)


class ElzaCoreAsyncV2(_EngineElzaCoreAsyncV2):
    """Contract-v2 async runtime plus bounded attachment, memory, preference and speech gates."""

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
        memory_context: V2MemoryContext | None = None,
        memory_write_runtime: V2MemoryWriteRuntime | None = None,
        skill_policy_release_gate: V2SkillPolicyReleaseGate | None = None,
        attachment_resolver: AttachmentResolverV2 | None = None,
        attachment_policy: AttachmentPolicyV2 | None = None,
    ) -> None:
        self.raw_provider = provider
        self.memory_write_runtime = memory_write_runtime
        self.attachment_runtime = V2AttachmentRuntime(
            resolver=attachment_resolver,
            policy=attachment_policy,
        )
        self._user_preferences_provider = _UserPreferencesProvider(provider)
        self._attachment_provider = _AttachmentResolvingProvider(
            self._user_preferences_provider,
            self.attachment_runtime,
        )
        self._memory_provider = _MemoryContextProvider(
            self._attachment_provider,
            memory_context,
        )
        super().__init__(
            provider=self._memory_provider,
            operations=operations,
            tool_registry=tool_registry,
            fresh_information_router=fresh_information_router,
            fresh_web_preflight=fresh_web_preflight,
            decision_engine=decision_engine,
            conversation_context=conversation_context,
            skill_policy_release_gate=skill_policy_release_gate,
        )

    async def stream(self, request: CoreRequestV2) -> AsyncIterator[CoreEvent]:
        self._memory_provider.prepare(request)
        preferences: UserPreferencesV2 | None = None
        try:
            async for event in super().stream(request):
                if event.event_type == "START":
                    yield event
                    try:
                        preferences = resolve_user_preferences(request)
                    except CoreError as exc:
                        yield self._error_event(
                            request,
                            sequence=event.sequence + 1,
                            code=exc.code,
                            message=exc.user_message,
                            category=exc.category.value.lower(),
                            retryable=exc.retryable,
                        )
                        return
                    self._user_preferences_provider.prepare(
                        request.request_id,
                        preferences.provider_instructions(request.language),
                    )
                    continue

                if event.event_type != "FINAL":
                    yield event
                    continue

                payload = dict(event.payload)
                payload["speech_text"] = speech_safe_text(str(payload.get("text", "")))
                metadata = dict(payload.get("metadata", {}))
                if preferences is not None:
                    directives = preferences.output_directives()
                    if directives:
                        metadata["output_directives"] = directives
                memory_metadata = self._memory_provider.metadata(request.request_id)
                if memory_metadata is not None:
                    metadata["memory"] = memory_metadata
                consumed_count = self._attachment_provider.consumed_count(request.request_id)
                if consumed_count:
                    metadata["attachments_consumed"] = consumed_count
                is_clarification = bool(metadata.get("clarification_required", False))
                if self.memory_write_runtime is not None and not is_clarification:
                    try:
                        write_result = await self.memory_write_runtime.process(
                            request,
                            final_text=str(payload.get("text", "")),
                        )
                        metadata["memory_write"] = dict(write_result.metadata)
                    except Exception:
                        metadata["memory_write"] = {
                            "status": "error",
                            "error_code": "memory_write_runtime_error",
                        }
                payload["metadata"] = metadata
                yield CoreEvent(
                    contract_version=event.contract_version,
                    request_id=event.request_id,
                    conversation_id=event.conversation_id,
                    sequence=event.sequence,
                    event_type=event.event_type,
                    payload=payload,
                )
        finally:
            self._memory_provider.clear(request.request_id)
            self._attachment_provider.clear(request.request_id)
            self._user_preferences_provider.clear(request.request_id)


__all__ = [
    "ElzaCoreAsyncV2",
    "MAX_PROVIDER_TOOL_ROUNDS",
    "MAX_PROVIDER_TOOL_CALLS",
]
