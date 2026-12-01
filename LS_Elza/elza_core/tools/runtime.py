"""Default-deny tool runtime."""

from __future__ import annotations

from .contracts import SideEffectLevel, ToolCall, ToolHandler, ToolResult, ToolSpec


class ToolRuntime:
    def __init__(self):
        self._specs: dict[str, ToolSpec] = {}
        self._handlers: dict[str, ToolHandler] = {}

    def register(self, spec: ToolSpec, handler: ToolHandler) -> None:
        spec.validate_schema_policy()
        self._specs[spec.id] = spec
        self._handlers[spec.id] = handler

    def execute(self, call: ToolCall) -> ToolResult:
        spec = self._specs.get(call.tool_id)
        handler = self._handlers.get(call.tool_id)
        if spec is None or handler is None:
            raise ValueError("Tool is not registered")
        if spec.side_effect not in {SideEffectLevel.NONE, SideEffectLevel.READ}:
            raise PermissionError("Write and destructive tools are denied by default")
        result = handler(call.arguments)
        if len(str(result.output)) > spec.max_output_chars:
            raise ValueError("Tool output exceeds policy")
        return result
