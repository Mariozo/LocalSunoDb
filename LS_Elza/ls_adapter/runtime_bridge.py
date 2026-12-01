"""LocalSunoDb adapter for the official Elza Core Contract V2 runtime."""

from __future__ import annotations

import asyncio
import inspect
import json
import sys
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from ..elza_core.async_runtime import ElzaCoreAsyncV2
from ..elza_core.async_tools import AsyncToolRegistry
from ..elza_core.contract_v2 import CoreRequestV2
from ..elza_core.providers.async_base import AsyncProviderEvent
from ..elza_core.providers.base import AIRequest, AIResult, ProviderCapabilities
from ..elza_core.tools.contracts import SideEffectLevel, ToolCall, ToolResult, ToolSpec


INVALID_TOOL_ARGUMENTS_KEY = "__ls_invalid_tool_arguments__"


def _run_async(awaitable: Any) -> Any:
    """Run Core V2 on a bounded loop that is reliable on Windows Python 3.13."""
    if sys.platform == "win32":
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            return runner.run(awaitable)
    return asyncio.run(awaitable)


def _selected_track(source: dict[str, Any]) -> dict[str, Any]:
    selected_track_id = str(source.get("selected_track_id") or "").strip()
    if not selected_track_id:
        return {}
    return {
        "track_id": selected_track_id,
        "title": source.get("title"),
        "workspace": source.get("workspace"),
        "category": source.get("main_category"),
        "local_family_title": source.get("local_family_title"),
    }


def _openai_tool_to_v2(item: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(item, dict) or item.get("type") != "function":
        return None
    name = str(item.get("name") or "").strip()
    if not name:
        return None
    schema = dict(item.get("parameters") or {})
    spec = ToolSpec(
        id=name,
        description=str(item.get("description") or ""),
        side_effect=SideEffectLevel.READ,
        input_schema=schema,
    )
    spec.validate_schema_policy()
    return {
        "id": name,
        "description": spec.description,
        "input_schema": schema,
        "side_effect": SideEffectLevel.READ.value,
        "metadata": {"host": "localsunodb", "read_only": True},
    }


def build_core_request_v2(
    *,
    conversation_id: str,
    message: str,
    context: dict[str, Any],
    tool_definitions: list[dict[str, Any]] | None = None,
    provider_input: list[dict[str, Any]] | None = None,
    instructions: str = "",
    request_id: str = "",
    message_id: str = "",
    language: str = "lv",
) -> CoreRequestV2:
    source = context if isinstance(context, dict) else {}
    tools = []
    for item in tool_definitions or []:
        converted = _openai_tool_to_v2(item)
        if converted is not None:
            tools.append(converted)

    context_items: list[dict[str, Any]] = []
    selected = _selected_track(source)
    if selected:
        context_items.append({
            "id": str(selected["track_id"]),
            "kind": "track",
            "label": str(selected.get("title") or ""),
            "data": {
                "workspace": selected.get("workspace"),
                "category": selected.get("category"),
                "local_family_title": selected.get("local_family_title"),
            },
        })

    selected_ids = [
        str(item).strip()
        for item in (source.get("selected_track_ids") or [])
        if str(item).strip()
    ]
    if selected_ids:
        context_items.append({
            "id": "ls-selection",
            "kind": "selection",
            "label": f"{len(selected_ids)} selected track(s)",
            "data": {"track_ids": selected_ids},
        })

    request_metadata: dict[str, Any] = {
        "host": "localsunodb",
        "app_version": str(source.get("app_version") or ""),
        "surface": str(source.get("active_tab") or "unknown"),
        "current_url": str(source.get("current_url") or ""),
        "migration_phase": "contract_v2",
    }
    if provider_input is not None:
        request_metadata["provider_input"] = [
            dict(item) if isinstance(item, dict) else item
            for item in provider_input
        ]
    if instructions:
        request_metadata["instructions"] = str(instructions)

    return CoreRequestV2.from_dict({
        "contract_version": "2",
        "conversation_id": str(conversation_id or "ls-elza"),
        "request_id": str(request_id or ("ls-v2-" + uuid.uuid4().hex)),
        "message_id": str(message_id or ("ls-msg-" + uuid.uuid4().hex)),
        "language": str(language or "lv"),
        "message": str(message),
        "context_snapshot": context_items,
        "capabilities": ["text", "vision", "tools", "async_events", "cancellation"],
        "tools": tools,
        "attachments": [],
        "provider_state": {},
        "metadata": request_metadata,
    })


def build_core_request(**kwargs: Any) -> CoreRequestV2:
    return build_core_request_v2(**kwargs)


def _response_item_for_input(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        return dict(item)
    model_dump = getattr(item, "model_dump", None)
    if callable(model_dump):
        return model_dump(exclude_none=True)
    if hasattr(item, "__dict__"):
        return {
            key: value
            for key, value in vars(item).items()
            if not key.startswith("_")
        }
    raise TypeError("Unsupported OpenAI Responses output item")


def _contract_tools_for_openai(tools: tuple[Any, ...]) -> list[dict[str, Any]]:
    result = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        tool_id = str(tool.get("id") or "").strip()
        if not tool_id:
            continue
        result.append({
            "type": "function",
            "name": tool_id,
            "description": str(tool.get("description") or ""),
            "parameters": dict(tool.get("input_schema") or {}),
        })
    return result


def _usage_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump(exclude_none=True)
        return dict(dumped) if isinstance(dumped, dict) else {}
    return {}


class OpenAIResponsesAsyncProvider:
    """Adapt OpenAI Responses calls to Core's async provider stream."""

    def __init__(
        self,
        *,
        create_response: Callable[[list[dict[str, Any]], str, list[dict[str, Any]]], Any],
    ):
        self._create_response = create_response

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            text=True,
            vision=True,
            tools=True,
            streaming=True,
            cancellation=True,
            usage=True,
        )

    async def stream(self, request: AIRequest, cancel_token: Any):
        if getattr(cancel_token, "cancelled", False):
            raise RuntimeError("Elza Core operation was cancelled")

        metadata = dict(request.metadata)
        request_metadata = metadata.get("request_metadata")
        if not isinstance(request_metadata, dict):
            request_metadata = {}
        provider_state = metadata.get("provider_state")
        if not isinstance(provider_state, dict):
            provider_state = {}

        state_input = provider_state.get("model_input")
        if isinstance(state_input, list):
            model_input = [
                dict(item) if isinstance(item, dict) else item
                for item in state_input
            ]
        else:
            initial = request_metadata.get("provider_input")
            if isinstance(initial, list):
                model_input = [
                    dict(item) if isinstance(item, dict) else item
                    for item in initial
                ]
            else:
                model_input = [dict(item) for item in request.messages]

        handled_call_ids = {
            str(item)
            for item in (provider_state.get("handled_tool_call_ids") or [])
            if str(item)
        }
        for item in request.messages:
            if not isinstance(item, dict) or item.get("role") != "tool":
                continue
            call_id = str(item.get("call_id") or "").strip()
            if not call_id or call_id in handled_call_ids:
                continue
            model_input.append({
                "type": "function_call_output",
                "call_id": call_id,
                "output": json.dumps(item.get("output"), ensure_ascii=False, default=str),
            })
            handled_call_ids.add(call_id)

        instructions = str(
            request_metadata.get("instructions") or request.instructions or ""
        )
        tools = _contract_tools_for_openai(request.tools)
        response = self._create_response(model_input, instructions, tools)
        if inspect.isawaitable(response):
            response = await response

        response_items = [
            _response_item_for_input(item)
            for item in (getattr(response, "output", None) or [])
        ]
        tool_calls = []
        for item in response_items:
            if item.get("type") != "function_call":
                continue
            raw_arguments = item.get("arguments", "{}")
            try:
                arguments = json.loads(str(raw_arguments or "{}"))
                if not isinstance(arguments, dict):
                    raise ValueError("tool arguments must be an object")
            except (TypeError, ValueError, json.JSONDecodeError):
                arguments = {INVALID_TOOL_ARGUMENTS_KEY: str(raw_arguments or "")}
            tool_calls.append({
                "id": str(item.get("call_id") or item.get("id") or ""),
                "tool_id": str(item.get("name") or ""),
                "arguments": arguments,
            })

        provider_metadata: dict[str, Any] = {}
        if tool_calls:
            provider_metadata = {
                "model_input": model_input + response_items,
                "handled_tool_call_ids": sorted(handled_call_ids),
            }

        yield AsyncProviderEvent.final(AIResult(
            text=str(getattr(response, "output_text", "") or ""),
            tool_calls=tuple(tool_calls),
            usage=_usage_dict(getattr(response, "usage", None)),
            provider_request_id=str(getattr(response, "id", "") or ""),
            provider_metadata=provider_metadata,
        ))


class LSAsyncReadOnlyToolRegistry(AsyncToolRegistry):
    """Expose existing synchronous LS read-only handlers to Core V2."""

    def __init__(self, *, handler: Callable[[ToolCall], ToolResult]):
        super().__init__()
        self._legacy_handler = handler

    def register_openai_tools(self, tool_definitions: list[dict[str, Any]]) -> None:
        for item in tool_definitions or []:
            converted = _openai_tool_to_v2(item)
            if converted is None:
                continue
            spec = ToolSpec(
                id=converted["id"],
                description=converted["description"],
                side_effect=SideEffectLevel.READ,
                input_schema=converted["input_schema"],
            )

            async def unused_handler(_arguments, _cancel_token, _spec=spec):
                raise RuntimeError(f"Unbound LS read-only tool: {_spec.id}")

            self.register(spec, unused_handler)

    async def execute(
        self,
        call: ToolCall,
        *,
        declared_side_effect: str,
        cancel_token: Any,
        action_plan: Any = None,
    ) -> ToolResult:
        if getattr(cancel_token, "cancelled", False):
            raise RuntimeError("Elza Core operation was cancelled")
        spec = self.spec(call.tool_id)
        if spec is None:
            raise ValueError(f"Unknown LS read-only tool: {call.tool_id}")
        if str(declared_side_effect) != spec.side_effect.value:
            raise ValueError("Declared tool side effect does not match LS tool")
        result = self._legacy_handler(call)
        if not isinstance(result, ToolResult):
            raise TypeError("LS read-only Core tool handler must return ToolResult")
        if result.call_id != call.id:
            raise ValueError("LS read-only tool result call ID mismatch")
        return result


class LSReadOnlyToolRuntime:
    """Compatibility wrapper retained for callers outside the V2 service."""

    def __init__(self, *, handler: Callable[[ToolCall], ToolResult]):
        self._handler = handler

    def execute(self, call: ToolCall) -> ToolResult:
        return self._handler(call)


def build_core_context_snapshot(context: dict[str, Any]) -> dict[str, Any]:
    source = context if isinstance(context, dict) else {}
    return {
        "selected_track": _selected_track(source),
        "selected_track_ids": [
            str(item).strip()
            for item in (source.get("selected_track_ids") or [])
            if str(item).strip()
        ],
        "active_tab": str(source.get("active_tab") or ""),
        "current_url": str(source.get("current_url") or ""),
    }


def validate_openai_tool_definitions(tool_definitions: list[dict[str, Any]]) -> None:
    for item in tool_definitions or []:
        if not isinstance(item, dict) or item.get("type") != "function":
            continue
        if _openai_tool_to_v2(item) is None:
            raise ValueError("Invalid LS Elza read-only tool contract.")


@dataclass(frozen=True)
class LSV2ExecutionResult:
    events: tuple[Any, ...]
    final_payload: dict[str, Any]

    @property
    def text(self) -> str:
        return str(self.final_payload.get("text") or "")

    @property
    def error(self) -> dict[str, Any] | None:
        value = self.final_payload.get("error")
        return dict(value) if isinstance(value, dict) else None

    @property
    def metadata(self) -> dict[str, Any]:
        value = self.final_payload.get("metadata")
        return dict(value) if isinstance(value, dict) else {}


async def execute_core_v2(
    *,
    request: CoreRequestV2,
    provider: OpenAIResponsesAsyncProvider,
    legacy_tool_handler: Callable[[ToolCall], ToolResult],
    tool_definitions: list[dict[str, Any]],
) -> LSV2ExecutionResult:
    registry = LSAsyncReadOnlyToolRegistry(handler=legacy_tool_handler)
    registry.register_openai_tools(tool_definitions)
    core = ElzaCoreAsyncV2(provider=provider, tool_registry=registry)
    events = [event async for event in core.stream(request)]
    if not events:
        raise RuntimeError("Core v2 returned no events")
    terminal = events[-1]
    if terminal.event_type not in {"FINAL", "ERROR", "CANCELLED"}:
        raise RuntimeError("Core v2 did not return a terminal event")
    if terminal.event_type != "FINAL":
        payload = dict(terminal.payload)
        return LSV2ExecutionResult(
            events=tuple(events),
            final_payload={"text": "", "error": payload, "metadata": {}},
        )
    return LSV2ExecutionResult(
        events=tuple(events),
        final_payload=dict(terminal.payload),
    )


@dataclass(frozen=True)
class LSBridgeError:
    code: str
    message: str
    category: str = ""
    retryable: bool = False


@dataclass(frozen=True)
class LSCoreResponse:
    text: str
    metadata: dict[str, Any]
    error: LSBridgeError | None = None
    speech_text: str = ""


def execute_core_request(
    *,
    request: CoreRequestV2,
    provider: OpenAIResponsesAsyncProvider,
    legacy_tool_handler: Callable[[ToolCall], ToolResult],
    tool_definitions: list[dict[str, Any]],
) -> LSCoreResponse:
    result = _run_async(execute_core_v2(
        request=request,
        provider=provider,
        legacy_tool_handler=legacy_tool_handler,
        tool_definitions=tool_definitions,
    ))
    terminal = result.events[-1]
    if terminal.event_type == "FINAL":
        payload = dict(terminal.payload)
        metadata = dict(payload.get("metadata") or {})
        return LSCoreResponse(
            text=str(payload.get("text") or ""),
            metadata=metadata,
            speech_text=str(payload.get("speech_text") or ""),
        )
    payload = dict(terminal.payload)
    raw_error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    return LSCoreResponse(
        text="",
        metadata={},
        error=LSBridgeError(
            code=str(raw_error.get("code") or "elza_core_request_failed"),
            message=str(raw_error.get("message") or "Elza Core request failed"),
            category=str(raw_error.get("category") or ""),
            retryable=bool(raw_error.get("retryable", False)),
        ),
    )


# Compatibility name for code that only inspects the provider class.
OpenAIResponsesProvider = OpenAIResponsesAsyncProvider
