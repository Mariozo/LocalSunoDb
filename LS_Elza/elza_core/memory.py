"""Host-neutral long-term memory data model for Elza Core Memory v1."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class MemoryKind(str, Enum):
    PREFERENCE = "preference"
    USER_FACT = "user_fact"
    PROJECT_FACT = "project_fact"
    DECISION = "decision"
    INSTRUCTION = "instruction"
    RELATIONSHIP_CONTEXT = "relationship_context"
    ENVIRONMENT_FACT = "environment_fact"


class MemoryState(str, Enum):
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    DELETED = "deleted"


class MemorySensitivity(str, Enum):
    STANDARD = "standard"
    SENSITIVE = "sensitive"


def _require_text(name: str, value: object) -> str:
    text = str(value or "")
    if not text.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return text


def _parse_iso8601(name: str, value: object) -> datetime:
    text = _require_text(name, value)
    normalized = f"{text[:-1]}+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"{name} must be a valid timezone-aware ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware ISO-8601 timestamp")
    return parsed


@dataclass(frozen=True)
class MemorySource:
    kind: str
    reference: str
    conversation_id: str = ""
    message_id: str = ""
    detail: str = ""

    def __post_init__(self) -> None:
        _require_text("source kind", self.kind)
        _require_text("source reference", self.reference)
        if self.conversation_id and not self.conversation_id.strip():
            raise ValueError("source conversation_id must not be whitespace")
        if self.message_id and not self.message_id.strip():
            raise ValueError("source message_id must not be whitespace")


@dataclass(frozen=True)
class MemoryItem:
    id: str
    scope: str
    kind: MemoryKind
    content: str
    created_at: str
    updated_at: str
    source: MemorySource
    confidence: float = 1.0
    sensitivity: MemorySensitivity = MemorySensitivity.STANDARD
    state: MemoryState = MemoryState.ACTIVE
    pinned: bool = False
    tags: tuple[str, ...] = ()
    supersedes_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_text("memory id", self.id)
        _require_text("memory scope", self.scope)
        _require_text("memory content", self.content)
        _parse_iso8601("created_at", self.created_at)
        _parse_iso8601("updated_at", self.updated_at)

        try:
            kind = MemoryKind(self.kind)
        except (TypeError, ValueError) as exc:
            raise ValueError("memory kind is invalid") from exc
        try:
            sensitivity = MemorySensitivity(self.sensitivity)
        except (TypeError, ValueError) as exc:
            raise ValueError("memory sensitivity is invalid") from exc
        try:
            state = MemoryState(self.state)
        except (TypeError, ValueError) as exc:
            raise ValueError("memory state is invalid") from exc

        if not isinstance(self.source, MemorySource):
            raise TypeError("memory source must be a MemorySource")

        confidence = float(self.confidence)
        if not 0.0 <= confidence <= 1.0:
            raise ValueError("memory confidence must be between 0.0 and 1.0")

        tags = tuple(self.tags)
        for tag in tags:
            _require_text("memory tag", tag)

        supersedes_id = self.supersedes_id
        if supersedes_id is not None:
            _require_text("supersedes_id", supersedes_id)
            if supersedes_id == self.id:
                raise ValueError("memory item cannot supersede itself")

        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "sensitivity", sensitivity)
        object.__setattr__(self, "state", state)
        object.__setattr__(self, "confidence", confidence)
        object.__setattr__(self, "tags", tags)
        object.__setattr__(self, "metadata", dict(self.metadata))
