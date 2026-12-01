"""Provider-neutral tool contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from ..model import SourceRef


class SideEffectLevel(str, Enum):
    NONE = "NONE"
    READ = "READ"
    WRITE = "WRITE"
    DESTRUCTIVE = "DESTRUCTIVE"


@dataclass(frozen=True)
class ToolSpec:
    id: str
    description: str
    side_effect: SideEffectLevel
    input_schema: dict[str, Any]
    timeout_seconds: float = 15.0
    max_output_chars: int = 30000

    def validate_schema_policy(self) -> None:
        if self.input_schema.get("type") != "object":
            raise ValueError("Tool input schema must be an object")
        if self.input_schema.get("additionalProperties") is not False:
            raise ValueError("Tool input schema must deny additional properties")


@dataclass(frozen=True)
class ToolCall:
    id: str
    tool_id: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    output: Any
    sources: tuple[SourceRef, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


ToolHandler = Callable[[dict[str, Any]], ToolResult]
