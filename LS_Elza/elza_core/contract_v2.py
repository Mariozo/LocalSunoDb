"""Language-neutral Elza Core Contract v2 data model.

Contract v2 is a parallel foundation. It does not change Contract v1 runtime
execution semantics or activate a v2 execution path in ElzaCore.handle().
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


CONTRACT_VERSION_V2 = "2"
EVENT_TYPES_V2 = frozenset(
    {
        "START",
        "TEXT_DELTA",
        "TOOL_STATUS",
        "SOURCE",
        "PROGRESS",
        "FINAL",
        "ERROR",
        "CANCELLED",
    }
)


def _require_v2(data: Mapping[str, Any]) -> None:
    if str(data.get("contract_version", "")) != CONTRACT_VERSION_V2:
        raise ValueError("Unsupported Elza Core Contract v2 version")


def _require_text(name: str, value: Any) -> str:
    text = str(value or "")
    if not text:
        raise ValueError(f"{name} must be a non-empty string")
    return text


@dataclass(frozen=True)
class ContextItemV2:
    id: str
    kind: str
    data: dict[str, Any]
    label: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ContextItemV2":
        return cls(
            id=_require_text("context id", data.get("id")),
            kind=_require_text("context kind", data.get("kind")),
            label=str(data.get("label", "")),
            data=dict(data.get("data", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"id": self.id, "kind": self.kind}
        if self.label:
            result["label"] = self.label
        result["data"] = dict(self.data)
        return result


@dataclass(frozen=True)
class AttachmentV2:
    id: str
    kind: str
    mime_type: str
    size_bytes: int
    content_ref: str
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AttachmentV2":
        size_bytes = int(data.get("size_bytes", 0))
        if size_bytes < 0:
            raise ValueError("attachment size_bytes must be >= 0")
        return cls(
            id=_require_text("attachment id", data.get("id")),
            kind=_require_text("attachment kind", data.get("kind")),
            mime_type=_require_text("attachment mime_type", data.get("mime_type")),
            size_bytes=size_bytes,
            content_ref=_require_text("attachment content_ref", data.get("content_ref")),
            metadata=dict(data.get("metadata", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "mime_type": self.mime_type,
            "size_bytes": self.size_bytes,
            "content_ref": self.content_ref,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ToolDeclarationV2:
    id: str
    description: str
    input_schema: dict[str, Any]
    side_effect: str
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ToolDeclarationV2":
        return cls(
            id=_require_text("tool id", data.get("id")),
            description=str(data.get("description", "")),
            input_schema=dict(data.get("input_schema", {})),
            side_effect=_require_text("tool side_effect", data.get("side_effect")),
            metadata=dict(data.get("metadata", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "description": self.description,
            "input_schema": dict(self.input_schema),
            "side_effect": self.side_effect,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ProvenanceItemV2:
    id: str
    kind: str
    label: str
    uri: str = ""
    detail: str = ""
    published_at: str = ""
    retrieved_at: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ProvenanceItemV2":
        return cls(
            id=_require_text("provenance id", data.get("id")),
            kind=_require_text("provenance kind", data.get("kind")),
            label=str(data.get("label", "")),
            uri=str(data.get("uri", "")),
            detail=str(data.get("detail", "")),
            published_at=str(data.get("published_at", "")),
            retrieved_at=str(data.get("retrieved_at", "")),
            metadata=dict(data.get("metadata", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"id": self.id, "kind": self.kind, "label": self.label}
        if self.uri:
            result["uri"] = self.uri
        if self.detail:
            result["detail"] = self.detail
        if self.published_at:
            result["published_at"] = self.published_at
        if self.retrieved_at:
            result["retrieved_at"] = self.retrieved_at
        result["metadata"] = dict(self.metadata)
        return result


@dataclass(frozen=True)
class ToolResultV2:
    call_id: str
    output: Any
    provenance: tuple[ProvenanceItemV2, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ToolResultV2":
        return cls(
            call_id=_require_text("tool result call_id", data.get("call_id")),
            output=data.get("output"),
            provenance=tuple(ProvenanceItemV2.from_dict(item) for item in data.get("provenance", ())),
            metadata=dict(data.get("metadata", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "output": self.output,
            "provenance": [item.to_dict() for item in self.provenance],
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ToolTraceEntry:
    call_id: str
    tool_id: str
    status: str
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ToolTraceEntry":
        return cls(
            call_id=_require_text("tool trace call_id", data.get("call_id")),
            tool_id=_require_text("tool trace tool_id", data.get("tool_id")),
            status=_require_text("tool trace status", data.get("status")),
            metadata=dict(data.get("metadata", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "tool_id": self.tool_id,
            "status": self.status,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ErrorInfoV2:
    code: str
    message: str
    category: str = ""
    retryable: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ErrorInfoV2":
        return cls(
            code=_require_text("error code", data.get("code")),
            message=str(data.get("message", "")),
            category=str(data.get("category", "")),
            retryable=bool(data.get("retryable", False)),
            metadata=dict(data.get("metadata", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "category": self.category,
            "retryable": self.retryable,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class CoreRequestV2:
    contract_version: str
    conversation_id: str
    request_id: str
    message_id: str
    language: str
    message: str
    context_snapshot: tuple[ContextItemV2, ...] = ()
    capabilities: tuple[str, ...] = ()
    tools: tuple[ToolDeclarationV2, ...] = ()
    attachments: tuple[AttachmentV2, ...] = ()
    provider_state: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CoreRequestV2":
        _require_v2(data)
        return cls(
            contract_version=CONTRACT_VERSION_V2,
            conversation_id=_require_text("conversation_id", data.get("conversation_id")),
            request_id=_require_text("request_id", data.get("request_id")),
            message_id=_require_text("message_id", data.get("message_id")),
            language=_require_text("language", data.get("language")),
            message=str(data.get("message", "")),
            context_snapshot=tuple(ContextItemV2.from_dict(item) for item in data.get("context_snapshot", ())),
            capabilities=tuple(str(item) for item in data.get("capabilities", ())),
            tools=tuple(ToolDeclarationV2.from_dict(item) for item in data.get("tools", ())),
            attachments=tuple(AttachmentV2.from_dict(item) for item in data.get("attachments", ())),
            provider_state=dict(data.get("provider_state", {})),
            metadata=dict(data.get("metadata", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_version": self.contract_version,
            "conversation_id": self.conversation_id,
            "request_id": self.request_id,
            "message_id": self.message_id,
            "language": self.language,
            "message": self.message,
            "context_snapshot": [item.to_dict() for item in self.context_snapshot],
            "capabilities": list(self.capabilities),
            "tools": [tool.to_dict() for tool in self.tools],
            "attachments": [item.to_dict() for item in self.attachments],
            "provider_state": dict(self.provider_state),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class CoreResponseV2:
    contract_version: str
    conversation_id: str
    request_id: str
    assistant_message_id: str
    reply_to_message_id: str
    text: str
    speech_text: str = ""
    tool_results: tuple[ToolResultV2, ...] = ()
    tool_trace: tuple[ToolTraceEntry, ...] = ()
    provenance: tuple[ProvenanceItemV2, ...] = ()
    provider_state: dict[str, Any] = field(default_factory=dict)
    error: ErrorInfoV2 | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CoreResponseV2":
        _require_v2(data)
        raw_error = data.get("error")
        return cls(
            contract_version=CONTRACT_VERSION_V2,
            conversation_id=_require_text("conversation_id", data.get("conversation_id")),
            request_id=_require_text("request_id", data.get("request_id")),
            assistant_message_id=_require_text("assistant_message_id", data.get("assistant_message_id")),
            reply_to_message_id=_require_text("reply_to_message_id", data.get("reply_to_message_id")),
            text=str(data.get("text", "")),
            speech_text=str(data.get("speech_text", "")),
            tool_results=tuple(ToolResultV2.from_dict(item) for item in data.get("tool_results", ())),
            tool_trace=tuple(ToolTraceEntry.from_dict(item) for item in data.get("tool_trace", ())),
            provenance=tuple(ProvenanceItemV2.from_dict(item) for item in data.get("provenance", ())),
            provider_state=dict(data.get("provider_state", {})),
            error=ErrorInfoV2.from_dict(raw_error) if isinstance(raw_error, Mapping) else None,
            metadata=dict(data.get("metadata", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_version": self.contract_version,
            "conversation_id": self.conversation_id,
            "request_id": self.request_id,
            "assistant_message_id": self.assistant_message_id,
            "reply_to_message_id": self.reply_to_message_id,
            "text": self.text,
            "speech_text": self.speech_text,
            "tool_results": [item.to_dict() for item in self.tool_results],
            "tool_trace": [item.to_dict() for item in self.tool_trace],
            "provenance": [item.to_dict() for item in self.provenance],
            "provider_state": dict(self.provider_state),
            "error": self.error.to_dict() if self.error is not None else None,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class CoreEvent:
    contract_version: str
    request_id: str
    conversation_id: str
    sequence: int
    event_type: str
    payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.contract_version != CONTRACT_VERSION_V2:
            raise ValueError("Unsupported Elza Core Contract v2 event version")
        _require_text("request_id", self.request_id)
        _require_text("conversation_id", self.conversation_id)
        if self.sequence < 1:
            raise ValueError("CoreEvent sequence must start at 1")
        if self.event_type not in EVENT_TYPES_V2:
            raise ValueError("Unsupported CoreEvent event_type")
        if self.event_type == "FINAL":
            response = CoreResponseV2.from_dict(self.payload)
            if response.request_id != self.request_id:
                raise ValueError("FINAL response request_id mismatch")
            if response.conversation_id != self.conversation_id:
                raise ValueError("FINAL response conversation_id mismatch")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CoreEvent":
        _require_v2(data)
        return cls(
            contract_version=CONTRACT_VERSION_V2,
            request_id=_require_text("request_id", data.get("request_id")),
            conversation_id=_require_text("conversation_id", data.get("conversation_id")),
            sequence=int(data.get("sequence", 0)),
            event_type=_require_text("event_type", data.get("event_type")),
            payload=dict(data.get("payload", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_version": self.contract_version,
            "request_id": self.request_id,
            "conversation_id": self.conversation_id,
            "sequence": self.sequence,
            "event_type": self.event_type,
            "payload": dict(self.payload),
        }
